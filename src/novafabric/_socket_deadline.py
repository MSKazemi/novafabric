"""Cut off one delivery's sockets when its total wall-clock deadline passes.

What a deadline built here does not bound: resolving the host name (the OS
resolver's own timeouts apply), and a connect still in progress, which only the
caller's socket ``timeout`` ends, once per address the name resolves to. A socket
that connects after the deadline is cut off at once. A TLS handshake is ended by
the socket ``timeout`` only too.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import http.client
    import urllib.request


class DeadlineSockets:
    """The sockets one delivery opened, so a watchdog can cut them off.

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


@contextmanager
def deadline_sockets(timeout_s: float) -> Iterator[DeadlineSockets]:
    """A :class:`DeadlineSockets` that expires *timeout_s* after entry.

    Read ``expired`` after the block too: a cut-off reply can still parse, as a
    short one.
    """
    sockets = DeadlineSockets()
    watchdog = threading.Timer(timeout_s, sockets.expire)
    watchdog.daemon = True
    watchdog.start()
    try:
        yield sockets
    finally:
        watchdog.cancel()


def deadline_opener(sockets: DeadlineSockets) -> urllib.request.OpenerDirector:
    """An opener whose HTTP(S) connections register their socket with *sockets*.

    Built on the stock handlers, so proxies (``HTTP(S)_PROXY``) behave exactly as
    they do under ``urllib.request.urlopen``. Redirects are not followed: a 3xx
    answer is raised as an ``HTTPError``. ``urllib`` follows a 301/302/303 answer
    to a POST by sending a **GET without the body**, so a followed redirect drops
    what was sent while the 200 that answers the GET reads as delivered.
    """
    # Here, not at module import: capture pays for this only when it sends.
    import http.client  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415

    def create_connection(*args: Any, **kwargs: Any) -> socket.socket:
        # Registered before ``connect`` returns: a proxy's CONNECT reply is read
        # inside it, one socket timeout per line it trickles.
        sock = socket.create_connection(*args, **kwargs)
        sockets.register(sock)
        return sock

    class _HTTPConnection(http.client.HTTPConnection):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._create_connection = create_connection

        def connect(self) -> None:
            super().connect()
            sockets.register(self.sock)

    class _HTTPSConnection(http.client.HTTPSConnection):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._create_connection = create_connection

        def connect(self) -> None:
            super().connect()
            sockets.register(self.sock)  # the TLS socket replaced the one above

    class _HTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(_HTTPConnection, req)

    class _HTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            context = getattr(self, "_context", None)
            return self.do_open(_HTTPSConnection, req, context=context)

    class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:
            return None  # the 3xx is then raised as an HTTPError

    return urllib.request.build_opener(_HTTPHandler(), _HTTPSHandler(), _NoRedirectHandler())
