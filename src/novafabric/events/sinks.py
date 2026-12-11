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
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx

from novafabric.capture._line_append import append_line
from novafabric.events.hygiene import redact_url, scrub_url
from novafabric.events.signing import SIGNATURE_HEADER

logger = logging.getLogger(__name__)

DEFAULT_MAX_RETRIES = 2
DEFAULT_TIMEOUT_S = 5.0
DEFAULT_BACKOFF_S = 0.5
#: Hard caps on whatever NOVA_EVENTS_MAX_RETRIES asks for, and on a single backoff sleep:
#: 0.5 * 2**attempt with a configured 10 retries blocked for minutes (review misc-2-10).
MAX_RETRIES_CAP = 5
MAX_BACKOFF_S = 5.0


class EventSink(Protocol):
    def send(self, record: dict[str, Any]) -> None: ...


@dataclass(frozen=True)
class DeliveryResult:
    """Outcome of one webhook delivery (used by the ADR-0192 alert audit trail).

    ``attempts`` counts every HTTP POST made, including bounded retries.
    ``status_code`` is the last HTTP status received, or None on a connect
    error (additive, ADR-0205 delivery-log support).
    """

    ok: bool
    attempts: int
    error: str | None = None
    status_code: int | None = None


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
        self._path.parent.mkdir(parents=True, exist_ok=True)
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        # "a+b": append, and readable so append_line can check the last byte.
        with self._path.open("a+b") as fh:
            append_line(fh, line, name=self._path.name)


class WebhookSink:
    """POSTs each event as JSON to one user-configured URL.

    Best-effort and fail-safe: delivery retries a **bounded** number of times
    (``max_retries``, default 2) with backoff, then gives up. All exceptions
    are swallowed and logged — a broken webhook must never break a capture,
    validation, or promotion. There is no queue, redelivery daemon, or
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
    ) -> None:
        self._url = url
        #: What logs, results and the audit trail may show: never the path/query,
        #: which for a Slack/Discord/Teams webhook is the secret (misc-2-04).
        self._shown_url = redact_url(url)
        self._timeout = timeout_s
        self._max_retries = min(max(0, max_retries), MAX_RETRIES_CAP)
        self._backoff = max(0.0, backoff_s)

    def send(self, record: dict[str, Any]) -> None:
        self.deliver(record)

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

        last_error: Exception | None = None
        last_status: int | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = httpx.post(
                    self._url, content=payload, headers=merged, timeout=self._timeout
                )
                last_status = response.status_code
                response.raise_for_status()
                return DeliveryResult(
                    ok=True, attempts=attempt + 1, status_code=response.status_code
                )
            except Exception as exc:  # noqa: BLE001 — fail-safe, never blocks
                last_error = exc
                if attempt < self._max_retries and self._backoff > 0:
                    time.sleep(min(self._backoff * (2**attempt), MAX_BACKOFF_S))
        error = scrub_url(str(last_error), self._url)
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
