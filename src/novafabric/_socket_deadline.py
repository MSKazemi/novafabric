"""Cut off one delivery's sockets when its total wall-clock deadline passes."""

from __future__ import annotations

import socket
import threading


class DeadlineSockets:
    """The sockets one webhook delivery opened, so a watchdog can cut them off.

    A client's ``timeout`` bounds each socket operation, not the request: a peer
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
            shutdown(sock)

    def expire(self) -> None:
        with self._lock:
            self._expired = True
            sockets = list(self._sockets)
        for sock in sockets:
            shutdown(sock)

    @property
    def expired(self) -> bool:
        with self._lock:
            return self._expired


def shutdown(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # already closed or never connected
