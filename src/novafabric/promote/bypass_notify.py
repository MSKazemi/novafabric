"""Bypass notification dispatch — fires when a SoD bypass is created.

Channels come from the environment (:func:`build_notifier_from_env`) and are wired
into every ``PromoteBundleStore`` by default, so every bypass path — ``nova seal
bypass`` and ``POST /api/seal/{capsule_id}/bypass`` — notifies. Until audit H3
(2026-10-22) nothing called the factory and nothing was ever sent.

:func:`dispatch_bypass_event` is the one entry point. It never raises: a bypass is
an emergency action, and a down webhook must not block it. A failure is logged,
and every bypass event is recorded in the hash-chained audit log as
``seal.bypass.notify`` with outcome ``delivered``, ``failed`` or
``not_configured``, so a bypass nobody was told about is still on the record. A
webhook URL is recorded as ``scheme://host[:port]`` only, because its path or
query may carry a token.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from novafabric.capsule._manifest_write import sealed_capsule_containing
from novafabric.capture._line_append import append_to_log

logger = logging.getLogger(__name__)

#: ``outcome`` values recorded in the ``seal.bypass.notify`` audit entry.
OUTCOME_DELIVERED = "delivered"
OUTCOME_FAILED = "failed"
OUTCOME_NOT_CONFIGURED = "not_configured"


# ---------------------------------------------------------------------------
# Event dataclass
# ---------------------------------------------------------------------------


@dataclass
class BypassEvent:
    event_type: str  # "bypass_created" (the only event emitted today)
    capsule_id: str
    bypass_uuid: str
    valid_until: str  # ISO-8601
    requester_keyid: str | None = None
    reason: str | None = None
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    #: ``nova seal bypass --notify`` addresses, as ``mailto:<addr>``. NovaFabric
    #: sends no email itself; a configured channel's receiver may relay to them.
    recipients: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "event_type": self.event_type,
            "capsule_id": self.capsule_id,
            "bypass_uuid": self.bypass_uuid,
            "valid_until": self.valid_until,
            "requester_keyid": self.requester_keyid,
            "reason": self.reason,
            "timestamp": self.timestamp,
            "recipients": list(self.recipients),
        }


# ---------------------------------------------------------------------------
# Protocol and errors
# ---------------------------------------------------------------------------


class BypassNotifier(Protocol):
    def notify(self, event: BypassEvent) -> None: ...


class BypassNotifyError(Exception):
    """One or more bypass notification channels failed.

    ``failed_channels`` names them (``"file"``, ``"webhook:<scheme://host>"``); the
    message carries no URL path, query or credential.
    """

    def __init__(self, failed_channels: list[str], reasons: list[str]) -> None:
        self.failed_channels = failed_channels
        self.reasons = reasons
        super().__init__("; ".join(reasons))


def webhook_origin(url: str) -> str:
    """``scheme://host[:port]`` of *url*: safe to log (path, query, userinfo dropped)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or "?"
        port = f":{parts.port}" if parts.port is not None else ""
    except ValueError:
        return "<unparseable URL>"
    return f"{parts.scheme or '?'}://{host}{port}"


# ---------------------------------------------------------------------------
# Null notifier (no channel configured)
# ---------------------------------------------------------------------------


class NullBypassNotifier:
    """No channel configured. :func:`dispatch_bypass_event` audits ``not_configured``."""

    def notify(self, event: BypassEvent) -> None:  # noqa: D102
        pass


# ---------------------------------------------------------------------------
# File notifier
# ---------------------------------------------------------------------------


class FileBypassNotifier:
    """Appends bypass events as JSON lines to an audit log file. Raises on failure."""

    def __init__(self, audit_log_path: Path) -> None:
        self._path = audit_log_path

    def notify(self, event: BypassEvent) -> None:
        line = json.dumps(event.as_dict(), ensure_ascii=False) + "\n"
        if sealed_capsule_containing(self._path) is not None:
            raise BypassNotifyError(["file"], ["file: the path is in a sealed capsule"])
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            append_to_log(self._path, line.encode("utf-8"))
        except OSError as exc:
            raise BypassNotifyError(
                ["file"], [f"file: {type(exc).__name__}: {exc.strerror or exc}"]
            ) from None


# ---------------------------------------------------------------------------
# Webhook notifier
# ---------------------------------------------------------------------------


class _DeadlineSockets:
    """The sockets one webhook delivery opened, so a watchdog can cut them off.

    ``urllib``'s ``timeout`` bounds each socket operation, not the request: a peer
    that sends one byte inside every timeout window holds the caller indefinitely
    (review r6 measured 24 s against a 5 s timeout). When the total deadline
    passes, the watchdog shuts down every socket the delivery opened, which
    unblocks the pending read.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self._expired = False

    def register(self, sock: socket.socket | None) -> None:
        if sock is None:
            return
        with self._lock:
            self._sockets.append(sock)
            expired = self._expired
        if expired:  # connected after the deadline fired: cut it off at once
            _shutdown(sock)

    def expire(self) -> None:
        with self._lock:
            self._expired = True
            sockets = list(self._sockets)
        for sock in sockets:
            _shutdown(sock)

    @property
    def expired(self) -> bool:
        with self._lock:
            return self._expired


def _shutdown(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # already closed or never connected


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect, so a 3xx reaches the caller as an ``HTTPError``.

    ``urllib`` follows a 301/302/303 answer to a POST by sending a **GET without
    the body** to the new location. Followed, a webhook URL that redirects (an
    ``http://`` URL moved to ``https://``, a renamed path) received no event, yet
    the delivery was audited as ``delivered``.
    """

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> None:
        return None


def _deadline_opener(sockets: _DeadlineSockets) -> urllib.request.OpenerDirector:
    """An opener whose HTTP(S) connections register their socket with *sockets*.

    Built on the stock handlers, so proxies (``HTTP(S)_PROXY``) behave exactly as
    they do under ``urllib.request.urlopen``. Redirects are not followed
    (:class:`_NoRedirectHandler`): a 3xx answer is a failed delivery.
    """

    class _HTTPConnection(http.client.HTTPConnection):
        def connect(self) -> None:
            super().connect()
            sockets.register(self.sock)

    class _HTTPSConnection(http.client.HTTPSConnection):
        def connect(self) -> None:
            super().connect()
            sockets.register(self.sock)

    class _HTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(_HTTPConnection, req)

    class _HTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            context = getattr(self, "_context", None)
            return self.do_open(_HTTPSConnection, req, context=context)

    return urllib.request.build_opener(_HTTPHandler(), _HTTPSHandler(), _NoRedirectHandler())


#: Upper bound on how much of a webhook's reply body is read.
_MAX_RESPONSE_BYTES = 64 * 1024


class WebhookBypassNotifier:
    """POSTs bypass events as JSON to a configured ``http(s)://`` URL.

    ``timeout_s`` is a **total wall-clock deadline** for one delivery (connect,
    send, and reading the reply), not a per-read socket timeout. Raises
    :class:`BypassNotifyError` when the POST fails, the endpoint answers with an
    error status or a redirect (never followed: it would drop the body), or the
    deadline passes. :func:`dispatch_bypass_event` contains
    it, so a failure never blocks a bypass, but it is no longer swallowed where
    nobody sees it.
    """

    def __init__(self, url: str, timeout_s: float = 5.0) -> None:
        self._url = url
        self._timeout = timeout_s

    @property
    def url(self) -> str:
        return self._url

    def notify(self, event: BypassEvent) -> None:
        origin = webhook_origin(self._url)
        channel = [f"webhook:{origin}"]
        if urlsplit(self._url).scheme not in ("http", "https"):
            raise BypassNotifyError(channel, [f"webhook {origin}: only http(s) URLs are sent"])
        body = json.dumps(event.as_dict(), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self._url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        deadline_exceeded = f"webhook {origin}: deadline of {self._timeout:g}s exceeded"
        sockets = _DeadlineSockets()
        watchdog = threading.Timer(self._timeout, sockets.expire)
        watchdog.daemon = True
        watchdog.start()
        try:
            # http(s) only (checked above); the opener is urlopen's, plus the watchdog.
            with _deadline_opener(sockets).open(req, timeout=self._timeout) as resp:
                resp.read(_MAX_RESPONSE_BYTES)
        except urllib.error.HTTPError as exc:
            reason = f"webhook {origin}: HTTP {exc.code}"
            if 300 <= exc.code < 400:
                # The Location is not named: like the URL's own path, it may carry a token.
                reason += " redirect, not followed (configure the final URL)"
            raise BypassNotifyError(channel, [reason]) from None
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
            if sockets.expired:
                raise BypassNotifyError(channel, [deadline_exceeded]) from None
            reason = getattr(exc, "reason", None) or type(exc).__name__
            raise BypassNotifyError(channel, [f"webhook {origin}: {reason}"]) from None
        finally:
            watchdog.cancel()
        if sockets.expired:
            # The reply finished just as the watchdog fired: still past the deadline.
            raise BypassNotifyError(channel, [deadline_exceeded])


# ---------------------------------------------------------------------------
# Multi notifier
# ---------------------------------------------------------------------------


class MultiBypassNotifier:
    """Fans out to every notifier, then raises one :class:`BypassNotifyError`
    naming each channel that failed. One failing channel never stops the others."""

    def __init__(self, notifiers: list[BypassNotifier]) -> None:
        self._notifiers = notifiers

    @property
    def notifiers(self) -> list[BypassNotifier]:
        return list(self._notifiers)

    def notify(self, event: BypassEvent) -> None:
        failed: list[str] = []
        reasons: list[str] = []
        for notifier in self._notifiers:
            try:
                notifier.notify(event)
            except BypassNotifyError as exc:
                failed.extend(exc.failed_channels)
                reasons.extend(exc.reasons)
            except Exception as exc:  # noqa: BLE001 — one channel never stops the rest
                failed.extend(channel_names(notifier))
                reasons.append(f"{type(notifier).__name__}: {type(exc).__name__}")
        if failed:
            raise BypassNotifyError(failed, reasons)


def channel_names(notifier: BypassNotifier) -> list[str]:
    """The configured channels of *notifier*, as recorded in the audit log."""
    if isinstance(notifier, MultiBypassNotifier):
        return [name for child in notifier.notifiers for name in channel_names(child)]
    if isinstance(notifier, FileBypassNotifier):
        return ["file"]
    if isinstance(notifier, WebhookBypassNotifier):
        return [f"webhook:{webhook_origin(notifier.url)}"]
    if isinstance(notifier, NullBypassNotifier):
        return []
    return [type(notifier).__name__]


# ---------------------------------------------------------------------------
# Factory: build from environment variables
# ---------------------------------------------------------------------------


def build_notifier_from_env() -> BypassNotifier:
    """Build the notifier from environment variables, read at call time.

    * ``NOVA_BYPASS_NOTIFY_FILE``    — path to append JSON-lines events to
    * ``NOVA_BYPASS_NOTIFY_WEBHOOK`` — ``http(s)://`` URL to POST events to

    Returns ``NullBypassNotifier`` when neither variable is set, and a
    ``MultiBypassNotifier`` when both are.
    """
    file_path = os.environ.get("NOVA_BYPASS_NOTIFY_FILE", "").strip()
    webhook_url = os.environ.get("NOVA_BYPASS_NOTIFY_WEBHOOK", "").strip()

    notifiers: list[BypassNotifier] = []
    if file_path:
        notifiers.append(FileBypassNotifier(Path(file_path).expanduser()))
    if webhook_url:
        notifiers.append(WebhookBypassNotifier(webhook_url))

    if len(notifiers) == 0:
        return NullBypassNotifier()
    if len(notifiers) == 1:
        return notifiers[0]
    return MultiBypassNotifier(notifiers)


# ---------------------------------------------------------------------------
# Dispatch: the one call every bypass path makes
# ---------------------------------------------------------------------------


def dispatch_bypass_event(notifier: BypassNotifier, event: BypassEvent) -> str:
    """Notify *event* through *notifier*; log and audit the outcome. Never raises.

    Returns the outcome: ``delivered``, ``failed`` or ``not_configured``.
    """
    channels = channel_names(notifier)
    failed: list[str] = []
    reasons: list[str] = []
    if not channels:
        outcome = OUTCOME_NOT_CONFIGURED
    else:
        try:
            notifier.notify(event)
            outcome = OUTCOME_DELIVERED
        except BypassNotifyError as exc:
            outcome, failed, reasons = OUTCOME_FAILED, exc.failed_channels, exc.reasons
        except Exception as exc:  # noqa: BLE001 — a bypass is never blocked by a notifier
            outcome, failed, reasons = OUTCOME_FAILED, channels, [type(exc).__name__]
    if outcome == OUTCOME_FAILED:
        logger.warning(
            "bypass notification failed: capsule=%s bypass=%s channels=%s%s",
            event.capsule_id,
            event.bypass_uuid,
            ", ".join(failed),
            # The file channel's reasons are our own words or an errno text.
            "".join(f" ({r})" for r in reasons if r.startswith("file:")),
            extra={
                "capsule_id": event.capsule_id,
                "bypass_uuid": event.bypass_uuid,
                "failed_channels": failed,
                "reasons": reasons,
            },
        )
    _audit(event, outcome, channels, failed, reasons)
    return outcome


def _audit(
    event: BypassEvent,
    outcome: str,
    channels: list[str],
    failed: list[str],
    reasons: list[str],
) -> None:
    """Append one ``seal.bypass.notify`` entry; an audit fault is logged, never raised."""
    try:
        from novafabric.audit import (  # noqa: PLC0415
            AuditEventType,
            AuditLog,
            resolve_audit_log_path,
        )

        details: dict[str, object] = {
            "event_type": event.event_type,
            "bypass_uuid": event.bypass_uuid,
            "valid_until": event.valid_until,
            "outcome": outcome,
            "channels": channels,
        }
        if failed:
            details["failed_channels"] = failed
            details["errors"] = [r[:300] for r in reasons]
        AuditLog(resolve_audit_log_path()).append(
            event_type=AuditEventType.SEAL_BYPASS_NOTIFY,
            actor="bypass-notifier",
            resource_id=event.capsule_id,
            details=details,
        )
    except Exception as exc:  # noqa: BLE001 — auditing never blocks a bypass
        logger.warning(
            "bypass notification audit append failed: %s",
            type(exc).__name__,
            extra={"bypass_uuid": event.bypass_uuid},
        )
