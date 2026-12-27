"""Ending the upstream request of a client that hung up.

A thread that waits for a silent upstream does not look at its client, so an
abandoned call held its thread and both connections until the upstream read limit
passed.
"""
from __future__ import annotations

import selectors
import socket
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

#: Longest wait before a newly watched connection is looked at.
_POLL_SECONDS = 0.25


class UpstreamAbort:
    """Ends one upstream request from another thread, by shutting down its socket.

    Give :meth:`trace` to httpx as the ``trace`` extension: it is the only way to
    reach the socket before the response headers have arrived.
    """

    def __init__(self) -> None:
        self.aborted = False
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()

    def trace(self, event: str, info: dict[str, Any]) -> None:
        if event.endswith((".connect_tcp.complete", ".start_tls.complete")):
            sock = info["return_value"].get_extra_info("socket")
            with self._lock:
                self._sock = sock
                if self.aborted:  # the client left while the proxy was connecting
                    self._shut()

    def __call__(self) -> None:
        with self._lock:
            self.aborted = True
            self._shut()

    def _shut(self) -> None:
        if self._sock is None:
            return
        try:
            # The plain socket call: SSLSocket.shutdown drops the TLS state that
            # the reading thread is using.
            socket.socket.shutdown(self._sock, socket.SHUT_RDWR)
        except OSError:
            pass  # closed already: there is nothing left to end


class HangupWatch:
    """One thread that calls back when the peer of a watched connection closes it.

    A client that closes only its sending side counts as gone: until something is
    written to it, that looks the same as a hang-up.
    """

    def __init__(self) -> None:
        self._watched: dict[socket.socket, Callable[[], None]] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    @contextmanager
    def watching(
        self, sock: socket.socket | None, gone: Callable[[], None],
    ) -> Iterator[None]:
        """Call *gone* once if the peer of *sock* closes while the block runs."""
        if sock is None:
            yield
            return
        with self._lock:
            self._watched[sock] = gone
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="proxy-hangup-watch", daemon=True,
                )
                self._thread.start()
        try:
            yield
        finally:
            with self._lock:
                self._watched.pop(sock, None)

    def _run(self) -> None:
        while True:
            with selectors.DefaultSelector() as selector:
                with self._lock:
                    if not self._watched:
                        self._thread = None
                        return
                    for sock in self._watched:
                        selector.register(sock, selectors.EVENT_READ, sock)
                for key, _events in selector.select(_POLL_SECONDS):
                    self._look(key.data)

    def _look(self, sock: socket.socket) -> None:
        with self._lock:
            if sock not in self._watched:
                return  # its request is over, and the socket may be closed
            try:
                peeked = sock.recv(1, socket.MSG_PEEK)
            except (BlockingIOError, TimeoutError):
                return
            except OSError:
                peeked = b""  # reset by the peer
            # Bytes the client sent past its request hide a later hang-up, and would
            # wake the watch for ever: stop watching it either way.
            gone = self._watched.pop(sock)
            if not peeked:
                gone()
