"""Event sinks: local log + optional webhook, fanned out (ADR-0137 D3/D4).

Mirrors the sink model proven in ``promote/bypass_notify.py``: a no-op
``NullSink`` default, an append-only ``FileSink``, a best-effort
``WebhookSink`` with **bounded** retries, and a ``MultiSink`` that fans out
and swallows per-sink failures. No sink failure may ever propagate into the
workload path — the emitter additionally wraps every ``send``.
"""

from __future__ import annotations

import json
import logging
import math
import socket
import threading
import time
import urllib.request
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from novafabric._socket_deadline import DeadlineSockets
from novafabric.capture._line_append import append_line
from novafabric.events.hygiene import redact_url, scrub_url
from novafabric.events.signing import SIGNATURE_HEADER

if TYPE_CHECKING:  # loaded by a webhook sink: every captured run imports this module
    import httpx

logger = logging.getLogger(__name__)

DEFAULT_MAX_RETRIES = 2
DEFAULT_TIMEOUT_S = 5.0
DEFAULT_BACKOFF_S = 0.5
#: Longest deadline one attempt may be given, whatever NOVA_EVENTS_TIMEOUT_S asks for.
MAX_TIMEOUT_S = 60.0
#: Hard caps on whatever NOVA_EVENTS_MAX_RETRIES asks for, and on a single backoff sleep:
#: 0.5 * 2**attempt with a configured 10 retries blocked for minutes (review misc-2-10).
MAX_RETRIES_CAP = 5
MAX_BACKOFF_S = 5.0
#: Longest delivery error that is returned, logged or recorded.
MAX_ERROR_CHARS = 512


#: True while this thread or task is POSTing to a webhook.
_DELIVERING: ContextVar[bool] = ContextVar("novafabric_webhook_delivering", default=False)


def _outside_delivery(_record: logging.LogRecord) -> bool:
    return not _DELIVERING.get()


# httpx logs every request's full URL, userinfo included, and the receiver's
# reason phrase at INFO. The sink logs its own failures, with a redacted URL.
logging.getLogger("httpx").addFilter(_outside_delivery)


class EventSink(Protocol):
    def send(self, record: dict[str, Any]) -> None: ...


@dataclass(frozen=True)
class DeliveryResult:
    """Outcome of one webhook delivery (used by the ADR-0192 alert audit trail).

    ``attempts`` counts every HTTP POST made, including bounded retries.
    ``status_code`` is the last HTTP status received, or None on a connect
    error (additive, ADR-0205 delivery-log support). ``partial`` marks a failed
    delivery that some recipients still received (email).
    """

    ok: bool
    attempts: int
    error: str | None = None
    status_code: int | None = None
    partial: bool = False


def is_outbound(sink: object) -> bool:
    """Whether *sink* sends records off this host (issue #276).

    Outbound sinks receive records without local-only payload keys
    (``hygiene.LOCAL_ONLY_PAYLOAD_KEYS``). A sink that does not declare
    ``outbound`` is treated as outbound — fail closed.
    """
    return bool(getattr(sink, "outbound", True))


class NullSink:
    """No-op sink — active when nothing is configured (the opt-out)."""

    outbound = False

    def send(self, record: dict[str, Any]) -> None:
        pass


class FileSink:
    """Appends each event as one JSON line to a local ``events.jsonl``.

    Works fully offline; the durable source of truth (ADR-0137 D3).

    Each record goes through :func:`~novafabric.capture._line_append.append_line`
    (a tolerant stream): one locked ``write`` per record, a write that fails
    part way is cut back off, and when the log ends in bytes with no newline
    (a writer killed mid-record) the new record starts on a line of its own.
    A plain buffered append glued the next record onto those bytes, and the
    readers (``nova events tail``, ``GET /api/alerts/recent``) skipped the
    merged line, losing both events.
    """

    outbound = False

    def __init__(self, path: Path) -> None:
        self._path = path

    def send(self, record: dict[str, Any]) -> None:
        from novafabric.capsule._manifest_write import (  # noqa: PLC0415
            SealedCapsuleError,
            check_export_target,
            say_skipped,
        )

        try:
            check_export_target(self._path)
        except SealedCapsuleError as exc:
            say_skipped(str(exc))  # events are emitted from inside the workload
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        # "a+b": append, and readable so append_line can check the last byte.
        with self._path.open("a+b") as fh:
            append_line(fh, line, name=self._path.name)


def env_proxy_for(url: httpx.URL) -> str | None:
    """The proxy URL the environment routes *url* through, or None for a direct connection.

    Evaluated against *url*'s host as written — a name, never an address it
    resolved to.

    This approximates httpx's own ``trust_env=True`` matching with the standard
    library only (httpx's matcher is private API): the scheme's proxy
    (``HTTP_PROXY`` / ``HTTPS_PROXY``) wins over ``ALL_PROXY``; a ``*`` anywhere
    in ``NO_PROXY`` disables proxies, as in httpx; other ``NO_PROXY`` entries go
    through ``urllib.request.proxy_bypass``. One known difference: urllib lets a
    ``.example.com`` entry also match ``example.com`` itself, where httpx matches
    only its subdomains — so the approximation can only err towards a direct,
    pinned connection, never towards an unpinned one.
    """
    proxies = urllib.request.getproxies()
    proxy = proxies.get(url.scheme) or proxies.get("all")
    if not proxy:
        return None
    no_proxy = proxies.get("no", "")
    if any(entry.strip() == "*" for entry in no_proxy.split(",")):
        return None
    if urllib.request.proxy_bypass(url.host):
        return None
    return proxy


def _delivery_error(exc: Exception, url: str, shown: str) -> str:
    """The bounded text of a failed delivery, safe to store and serve.

    The receiver chooses the reason phrase, the ``Location`` header and the
    bytes of a broken reply, all of which httpx quotes, so none of those
    messages is passed on: the status code or the error type says what happened.
    """
    import httpx  # noqa: PLC0415

    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        status = f"HTTP {code} {httpx.codes.get_reason_phrase(code)}".rstrip()
        text = f"{status} from {shown}"
    elif isinstance(exc, (httpx.ProtocolError, httpx.ProxyError)):
        text = f"{type(exc).__name__} from {shown}"
    else:
        text = scrub_url(str(exc), url)
    return text[:MAX_ERROR_CHARS]


def _bounded_timeout(timeout_s: float) -> float:
    """*timeout_s* within (0, MAX_TIMEOUT_S]; unusable values use the default."""
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        return DEFAULT_TIMEOUT_S
    return min(timeout_s, MAX_TIMEOUT_S)


class WebhookSink:
    """POSTs each event as JSON to one user-configured URL.

    Best-effort and fail-safe: delivery retries a **bounded** number of times
    (``max_retries``, default 2) with backoff, then gives up. All exceptions
    are swallowed and logged — a broken webhook must never break a capture,
    validation, or promotion. ``timeout_s`` (at most 60) is also the total
    deadline of one attempt, so a receiver that trickles its reply cannot hold
    the caller; only the name lookup is outside it. There is no queue, redelivery daemon, or
    delivery guarantee (the local log holds the durable record).
    """

    outbound = True

    def __init__(
        self,
        url: str,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_s: float = DEFAULT_BACKOFF_S,
        connect_addresses: Sequence[str] = (),
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """*connect_addresses*, when given, are the only addresses connected to.

        They are the addresses an SSRF check approved for *url*'s host
        (``server.webhooks.resolve_delivery_target``). The request then goes to
        one of them, tried in order, with the ``Host`` header and the TLS server
        name (SNI, and so certificate verification) still naming the original
        host — never to a second lookup of the name, which could answer with an
        address that was never checked. *transport* is for tests.
        """
        # Here, not at the first delivery: the import would count against that one's time.
        import httpx  # noqa: F401, PLC0415

        self._url = url
        self._addresses = tuple(connect_addresses)
        self._transport = transport
        #: What logs, results and the audit trail may show: never the path/query,
        #: which for a Slack/Discord/Teams webhook is the secret (misc-2-04).
        self._shown_url = redact_url(url)
        self._timeout = _bounded_timeout(timeout_s)
        self._max_retries = min(max(0, max_retries), MAX_RETRIES_CAP)
        self._backoff = max(0.0, backoff_s)

    def send(self, record: dict[str, Any]) -> None:
        self.deliver(record)

    def _post(self, payload: bytes, headers: dict[str, str]) -> httpx.Response:
        """One POST: by name, or to the first pinned address that accepts a connection.

        Pinning applies to a **direct** connection only. When the environment
        routes *url*'s original host through a proxy (``HTTP(S)_PROXY`` /
        ``ALL_PROXY``, not exempted by ``NO_PROXY``, decided exactly as httpx
        decides it), the POST goes through that proxy by name, as before
        pinning existed: the proxy resolves the name, so where it connects is
        outside the pinning guarantee.
        """
        import httpx  # noqa: PLC0415

        sockets = DeadlineSockets()
        duplicates: list[socket.socket] = []

        def watch(event: str, info: dict[str, Any]) -> None:
            if event.endswith(".connect_tcp.complete"):
                sock = info["return_value"].get_extra_info("socket")
                if sock is not None:
                    # A duplicate: TLS wrapping detaches the original object,
                    # and the handshake must be cut off too.
                    duplicates.append(sock.dup())
                    sockets.register(duplicates[-1])

        expired = f"delivery deadline of {self._timeout:g}s exceeded"
        watchdog = threading.Timer(self._timeout, sockets.expire)
        watchdog.daemon = True
        watchdog.start()
        try:
            response = self._send(payload, headers, sockets, watch)
        except Exception as exc:
            if sockets.expired:
                raise httpx.TimeoutException(expired) from exc
            raise
        finally:
            watchdog.cancel()
            for duplicate in duplicates:
                duplicate.close()
        if sockets.expired:  # a cut-off reply can still parse, as a short one
            raise httpx.TimeoutException(expired)
        return response

    def _send(
        self,
        payload: bytes,
        headers: dict[str, str],
        sockets: DeadlineSockets,
        watch: Callable[[str, dict[str, Any]], None],
    ) -> httpx.Response:
        import httpx  # noqa: PLC0415

        url = httpx.URL(self._url)
        pin = bool(self._addresses) and env_proxy_for(url) is None
        extensions: dict[str, Any] = {"trace": watch}
        sent_headers = dict(headers)
        targets = [url]
        if pin:
            # The name the receiver and its certificate expect, not the address.
            sent_headers["Host"] = url.netloc.decode("ascii")
            if url.scheme == "https":
                extensions["sni_hostname"] = url.raw_host.decode("ascii")
            targets = [url.copy_with(host=a) for a in self._addresses]
        # An explicit transport also switches off httpx's own proxy lookup, which
        # would otherwise be made against the address, not the name it was
        # decided for. SSL_CERT_FILE/SSL_CERT_DIR are still honoured.
        transport = self._transport
        if pin and transport is None:
            transport = httpx.HTTPTransport()
        last_error: httpx.ConnectError | None = None
        with httpx.Client(timeout=self._timeout, transport=transport) as client:
            for target in targets:
                request = client.build_request(
                    "POST", target, content=payload, headers=sent_headers, extensions=extensions
                )
                try:
                    # Only the status is used: the receiver chooses how long the
                    # rest is, so it is not read.
                    response = client.send(request, stream=True)
                    response.close()
                    return response
                except httpx.ConnectError as exc:
                    if sockets.expired:
                        raise
                    last_error = exc  # as a by-name connect would: try the next address
        assert last_error is not None  # targets is never empty
        raise last_error

    def deliver(
        self,
        record: dict[str, Any],
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> DeliveryResult:
        """Same bounded-retry POST loop as :meth:`send`, reporting the outcome.

        Used by the ADR-0192 alert router so every delivery attempt can be
        audited; still fail-safe — no exception ever propagates.

        Additive ADR-0205 parameters (defaults keep behavior byte-identical):
        *body* sends exactly those bytes instead of serializing *record* (so a
        detached signature can cover the exact bytes sent), and *headers* are
        merged over the defaults (e.g. the ``t=...,v1=...`` delivery
        signature and the ``X-NovaFabric-*`` delivery headers).
        """
        payload = (
            body
            if body is not None
            else json.dumps(record, ensure_ascii=False).encode("utf-8")
        )
        merged = {"Content-Type": "application/json"}
        signature = record.get("signature")
        if isinstance(signature, dict) and signature.get("value"):
            merged[SIGNATURE_HEADER] = str(signature["value"])
        if headers:
            merged.update(headers)

        last_error: Exception = RuntimeError("nothing was sent")
        last_status: int | None = None
        for attempt in range(self._max_retries + 1):
            quiet = _DELIVERING.set(True)
            try:
                response = self._post(payload, merged)
                last_status = response.status_code
                response.raise_for_status()
                return DeliveryResult(
                    ok=True, attempts=attempt + 1, status_code=response.status_code
                )
            except Exception as exc:  # noqa: BLE001 — fail-safe, never blocks
                last_error = exc
                if attempt < self._max_retries and self._backoff > 0:
                    time.sleep(min(self._backoff * (2**attempt), MAX_BACKOFF_S))
            finally:
                _DELIVERING.reset(quiet)
        error = _delivery_error(last_error, self._url, self._shown_url)
        logger.warning(
            "lifecycle webhook delivery failed url=%s after %d attempt(s): %s",
            self._shown_url,
            self._max_retries + 1,
            error,
        )
        return DeliveryResult(
            ok=False,
            attempts=self._max_retries + 1,
            error=error,
            status_code=last_status,
        )


class MultiSink:
    """Fans out to all configured sinks; swallows per-sink exceptions."""

    outbound = True

    def __init__(self, sinks: list[EventSink]) -> None:
        self._sinks = sinks

    def send(self, record: dict[str, Any]) -> None:
        self.send_split(record, record)

    def send_split(self, local: dict[str, Any], outbound: dict[str, Any]) -> None:
        """*local* to local sinks, *outbound* to sinks that leave the host (#276)."""
        for sink in self._sinks:
            try:
                if isinstance(sink, MultiSink):
                    sink.send_split(local, outbound)
                else:
                    sink.send(outbound if is_outbound(sink) else local)
            except Exception as exc:  # noqa: BLE001 — fail-safe, never blocks
                logger.warning(
                    "lifecycle event sink %s raised: %s", type(sink).__name__, exc
                )
