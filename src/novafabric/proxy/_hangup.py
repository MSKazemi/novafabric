"""Ending the upstream request of a client that hung up during a streamed reply.

A thread that waits for a silent upstream does not look at its client, so an
abandoned call held its thread and both connections until the upstream read limit
passed.

A request is ended only once the upstream's response headers have arrived. Before
that the upstream may not have read it, and a server that sees the connection
close first drops it (ASGI servers do); no wait is long enough to rule that out.
So a call still waiting for headers is held. Linux only.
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
#: ``poll`` reports this when the peer closes, whatever it sent before. Linux, the
#: supported platform; nothing is watched elsewhere.
_PEER_CLOSED = getattr(select, "POLLRDHUP", 0x2000)


class UpstreamAbort:
    """Ends one upstream request from another thread, by shutting down its socket."""

    def __init__(self) -> None:
        self.aborted = False
        #: The ``httpx.Response`` under way, set by :meth:`HangupWatch.watching`.
        self.response: Any = None

    def __call__(self) -> None:
        self.aborted = True
        stream = self.response.extensions.get("network_stream")
        if stream is None:
            return
        try:
            # The plain socket call: SSLSocket.shutdown drops the TLS state that
            # the reading thread is using.
            socket.socket.shutdown(stream.get_extra_info("socket"), socket.SHUT_RDWR)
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
    def watching(
        self, sock: socket.socket | None, abort: UpstreamAbort, response: Any,
    ) -> Iterator[None]:
        """End *response* with *abort* if the peer of *sock* closes while the block
        runs, or closed before it."""
        if sock is None or sys.platform != "linux":
            yield
            return
        abort.response = response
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
            watched = {sock.fileno(): sock for sock in self._watched}
            for fd in watched:
                poller.register(fd, _PEER_CLOSED)
        for fd, _events in poller.poll(_POLL_SECONDS * 1000):
            with self._lock:
                # None: its request is over, and the socket may be closed.
                abort = self._watched.pop(watched[fd], None)
                if abort is not None:
                    abort()
        return True
