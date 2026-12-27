"""Ending the upstream request of a client that hung up.

A thread that waits for a silent upstream does not look at its client, so an
abandoned call held its thread and both connections until the upstream read limit
passed.

The upstream request is never ended before it has been sent: a client's message
reaches the upstream whether or not the client waits for the answer.
"""
from __future__ import annotations

import logging
import select
import socket
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

_log = logging.getLogger(__name__)

#: How long one look at the watched connections lasts.
_POLL_SECONDS = 0.25
#: How long after its request was sent a call is left alone. A server that has not
#: read the body yet when the connection closes drops the request (ASGI servers do).
_SENT_GRACE_SECONDS = 1.0
#: ``poll`` reports this when the peer closes, whatever it sent before. Linux, the
#: supported platform; nothing is watched elsewhere.
_PEER_CLOSED = getattr(select, "POLLRDHUP", 0x2000)


class UpstreamAbort:
    """Ends one upstream request from another thread, by shutting down its socket.

    Give :meth:`trace` to httpx as the ``trace`` extension: it is the only way to
    reach the socket before the response headers have arrived, and to know that the
    request has been sent. Call the object only once :meth:`ready` is true.
    """

    def __init__(self) -> None:
        self.aborted = False
        self._sock: socket.socket | None = None
        self._ready_at: float | None = None

    def trace(self, event: str, info: dict[str, Any]) -> None:
        if event.endswith((".connect_tcp.complete", ".start_tls.complete")):
            self._sock = info["return_value"].get_extra_info("socket")
        elif event.endswith(".receive_response_headers.started"):
            # Also after a write the upstream cut short. A tunnel's CONNECT is not
            # the client's request.
            if info["request"].method != b"CONNECT":
                self._ready_at = time.monotonic() + _SENT_GRACE_SECONDS

    def ready(self) -> bool:
        """True once the request has been sent and the upstream had time to read it."""
        return self._ready_at is not None and time.monotonic() >= self._ready_at

    def __call__(self) -> None:
        self.aborted = True
        if self._sock is None:
            return
        try:
            # The plain socket call: SSLSocket.shutdown drops the TLS state that
            # the reading thread is using.
            socket.socket.shutdown(self._sock, socket.SHUT_RDWR)
        except OSError:
            pass  # closed already: there is nothing left to end


class HangupWatch:
    """One thread that ends the upstream request of a client that closed.

    A client that closes only its sending side counts as gone: until something is
    written to it, that looks the same as a hang-up.
    """

    def __init__(self) -> None:
        self._watched: dict[socket.socket, UpstreamAbort] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    @contextmanager
    def watching(self, sock: socket.socket | None, abort: UpstreamAbort) -> Iterator[None]:
        """Call *abort* if the peer of *sock* has closed while the block runs."""
        if sock is None or sys.platform != "linux":
            yield
            return
        with self._lock:
            self._watched[sock] = abort
            if self._thread is None:
                self._start()
        try:
            yield
        finally:
            with self._lock:
                self._watched.pop(sock, None)

    def _start(self) -> None:
        thread = threading.Thread(target=self._run, name="proxy-hangup-watch", daemon=True)
        try:
            thread.start()
        except RuntimeError as exc:  # no more threads: the call goes on unwatched
            _log.warning("proxy: cannot watch for clients that hang up: %s", exc)
            return
        self._thread = thread  # only once it runs, so that a later call tries again

    def _run(self) -> None:
        while True:
            try:
                if not self._look():
                    return
            except Exception as exc:  # noqa: BLE001 - one bad look never ends the watch
                _log.warning("proxy: could not look for clients that hung up: %r", exc)
                time.sleep(_POLL_SECONDS)

    def _look(self) -> bool:
        """Wait up to one period for a hang-up. False when nothing is left to watch."""
        poller = select.poll()  # needs no file descriptor, unlike epoll
        with self._lock:
            if not self._watched:
                self._thread = None
                return False
            ready = {s.fileno(): s for s, abort in self._watched.items() if abort.ready()}
            for fd in ready:
                poller.register(fd, _PEER_CLOSED)
        for fd, _events in poller.poll(_POLL_SECONDS * 1000):
            with self._lock:
                # None: its request is over, and the socket may be closed.
                abort = self._watched.pop(ready[fd], None)
                if abort is not None:
                    abort()
        return True
