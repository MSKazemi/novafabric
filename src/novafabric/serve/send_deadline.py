"""Close a ``nova serve`` connection whose response makes no progress.

A client that stops reading leaves a built response, or the stream producing
one, held for as long as it likes: uvicorn sets no time limit on sending, and
closing the transport waits for the unsent bytes too. The watch is on the
connection and not on the ASGI ``send``, which returns at once for a body handed
over in one piece.

"Unsent" is what the transport holds plus, on Linux, what the kernel has not had
acknowledged. Progress is either of them going down, so a slow client, a large
download and a quiet event stream are all left alone. The kernel's figure is
also the only one that sees what a TLS transport has passed to its socket.
"""

from __future__ import annotations

import array
import asyncio
import contextlib
import logging
import os
import socket
import struct
import sys
from typing import Any, Final

from uvicorn.protocols.http.auto import AutoHTTPProtocol

__all__ = [
    "DEFAULT_SEND_TIMEOUT_S",
    "ENV_SEND_TIMEOUT_S",
    "send_deadline_protocol",
    "send_timeout_seconds",
]

DEFAULT_SEND_TIMEOUT_S: Final[float] = 60.0
ENV_SEND_TIMEOUT_S: Final[str] = "NOVA_SERVE_SEND_TIMEOUT_S"

logger = logging.getLogger(__name__)


def send_timeout_seconds() -> float:
    """Seconds a send may make no progress (:data:`ENV_SEND_TIMEOUT_S`); ``0`` is off."""
    raw = os.environ.get(ENV_SEND_TIMEOUT_S, "").strip()
    if not raw:
        return DEFAULT_SEND_TIMEOUT_S
    if raw.isascii() and raw.isdigit():
        return float(raw)
    logger.warning(
        "%s=%r is not a whole number of seconds; using %g",
        ENV_SEND_TIMEOUT_S, raw, DEFAULT_SEND_TIMEOUT_S,
    )
    return DEFAULT_SEND_TIMEOUT_S


def _unacknowledged(sock: Any) -> int:
    """Bytes in the kernel's send queue (``SIOCOUTQ``); 0 where that cannot be asked."""
    if sys.platform != "linux":
        return 0
    import fcntl  # noqa: PLC0415 - absent on Windows
    import termios  # noqa: PLC0415

    queued = array.array("i", [0])
    try:
        fcntl.ioctl(sock.fileno(), termios.TIOCOUTQ, queued)
    except OSError:
        return 0
    return queued[0]


class _SendWatch:
    """The timer of one connection. :meth:`stop` must be called when it is lost."""

    def __init__(self, transport: asyncio.Transport, timeout_s: float) -> None:
        self._transport = transport
        self._socket = transport.get_extra_info("socket")
        self._timeout_s = timeout_s
        self._interval_s = min(1.0, timeout_s / 4)
        self._loop = asyncio.get_running_loop()
        self._held = 0
        self._queued = 0
        self._since: float | None = None
        self._timer = self._loop.call_later(self._interval_s, self._check)

    def stop(self) -> None:
        self._timer.cancel()

    def _check(self) -> None:
        held = self._transport.get_write_buffer_size()
        queued = _unacknowledged(self._socket)
        now = self._loop.time()
        if not held and not queued:
            self._since = None
        elif self._since is None or held < self._held or queued < self._queued:
            self._since = now
        elif now - self._since >= self._timeout_s:
            self._close()
            return
        self._held, self._queued = held, queued
        self._timer = self._loop.call_later(self._interval_s, self._check)

    def _close(self) -> None:
        logger.warning(
            "closed a connection whose response made no progress for %g s (%s)",
            self._timeout_s, ENV_SEND_TIMEOUT_S,
        )
        # A reset, so that the kernel drops its queue as well.
        with contextlib.suppress(OSError):
            self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        self._transport.abort()


def send_deadline_protocol(timeout_s: float) -> type[asyncio.Protocol]:
    """uvicorn's HTTP protocol, closing a send that stalls for *timeout_s* seconds.

    For ``uvicorn.run(http=...)``. A connection upgraded to a WebSocket stays
    watched.
    """
    base: Any = AutoHTTPProtocol

    class SendDeadlineProtocol(base):  # type: ignore[misc]
        def connection_made(self, transport: asyncio.Transport) -> None:
            super().connection_made(transport)
            self._send_watch = _SendWatch(transport, timeout_s)

        def connection_lost(self, exc: Exception | None) -> None:
            self._send_watch.stop()
            super().connection_lost(exc)

        def handle_websocket_upgrade(self, *args: Any) -> None:
            super().handle_websocket_upgrade(*args)
            # The transport now reports to the WebSocket protocol, not here.
            upgraded: Any = self.transport.get_protocol()
            if upgraded is self:
                return
            watch, lost = self._send_watch, upgraded.connection_lost

            def connection_lost(exc: Exception | None) -> None:
                watch.stop()
                lost(exc)

            upgraded.connection_lost = connection_lost

    return SendDeadlineProtocol
