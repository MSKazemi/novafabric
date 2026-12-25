"""The client side of a streamed relay, shared by ``nova api-proxy`` and the HTTP
MCP proxy: a response written piece by piece through a stdlib
``BaseHTTPRequestHandler``.
"""
from __future__ import annotations

import ipaddress
import logging
from typing import Any, Protocol

from novafabric.serve.allowed_hosts import is_allowed_host, is_own_origin

_log = logging.getLogger(__name__)

#: Largest request body a proxy reads; the body is held in memory.
MAX_REQUEST_BODY_BYTES = 32 * 1024 * 1024


def browser_refusal(headers: Any, listen_host: str, allowed: frozenset[str]) -> str | None:
    """Why a proxy listening on *listen_host* does not forward a request with *headers*.

    Forwarding replaces ``Host`` and adds the upstream URL's credentials, so a page
    in the user's browser must be stopped here: by ``Host`` when it rebinds its own
    name to the listener, and by ``Origin`` when it asks across sites. A cross-site
    ``GET`` (an image, a script, a navigation) carries no ``Origin``, so a
    ``Sec-Fetch-Site`` other than ``same-origin`` or ``none`` is refused too. API and
    MCP clients send neither header.
    """
    hosts = headers.get_all("Host", [])
    listen = listen_host.lower()
    named = allowed | ({listen} - {"", "0.0.0.0"})
    if not is_allowed_host(hosts, named):
        # On a network bind a client may use any address of this machine; an
        # address, unlike a name, cannot be rebound.
        network_bind = not (listen == "localhost" or listen.startswith("127."))
        if not (network_bind and len(hosts) == 1 and _is_ip_host(hosts[0])):
            return "Host not allowed (see --allowed-host)"
    sites = headers.get_all("Sec-Fetch-Site", [])
    if not is_own_origin(headers.get_all("Origin", []), hosts[0], allowed) or any(
        site not in ("same-origin", "none") for site in sites
    ):
        return "cross-origin request refused"
    return None


def _is_ip_host(value: str) -> bool:
    """True when the ``Host`` value is an IPv4 address, with or without a port."""
    name, _, port = value.partition(":")
    if port and not port.isdigit():
        return False
    try:
        ipaddress.IPv4Address(name)  # the listener is IPv4 only
    except ValueError:
        return False
    return True


class QuietHangUp:
    """For a ``BaseHTTPRequestHandler``: a client that hangs up early is one log line.

    ``socketserver`` prints a traceback for what a handler lets out. A failing upstream
    connection is answered where it happens, so what arrives here is the client's.
    """

    def handle(self) -> None:
        try:
            super().handle()  # type: ignore[misc]
        except ConnectionError as exc:
            _log.warning("a client closed its connection early (%s)", type(exc).__name__)


def read_request_body(handler: Any) -> bytes | None:
    """The request body, or ``None`` after answering 400, 411 or 413 without
    reading it."""
    if handler.headers.get("Transfer-Encoding"):
        # A chunked body is not decoded here; without this it was read as empty
        # and an empty request was forwarded in its place.
        handler.send_error(411, "a request body needs Content-Length")
        return None
    try:
        length = int(handler.headers.get("Content-Length") or "0")
    except ValueError:
        length = -1
    if 0 <= length <= MAX_REQUEST_BODY_BYTES:
        return bytes(handler.rfile.read(length)) if length else b""
    handler.send_error(400 if length < 0 else 413)
    return None


class ResponseSink(Protocol):
    """Where a proxy's stream relay writes the client's response."""

    def start(
        self, status: int, content_type: str | None,
        headers: list[tuple[str, str]], length: int | None,
    ) -> None:
        """Send the status and headers; ``length`` None means the body is streamed."""

    def write(self, data: bytes) -> None:
        """Send body bytes now. Raises :class:`OSError` once the client has gone."""

    def end(self) -> None:
        """Mark a streamed body complete. Not called for a stream cut short."""


class HandlerSink:
    """A :class:`ResponseSink` over one ``BaseHTTPRequestHandler`` request.

    A streamed body goes out with chunked transfer encoding to an HTTP/1.1 client:
    the terminating chunk is sent only by :meth:`end`, so a stream the upstream cut
    short reaches the client visibly incomplete. An HTTP/1.0 client cannot take
    chunks; its stream ends with the connection close. Either way the connection
    closes after the response.
    """

    def __init__(self, handler: Any, write_timeout_s: float | None = None) -> None:
        self._handler = handler
        self._chunked = False
        if write_timeout_s is not None:
            # A client that stops reading must not hold this thread and the
            # upstream stream forever: a blocked write raises TimeoutError (an
            # OSError), which the relay treats as the client having gone.
            handler.connection.settimeout(write_timeout_s)

    def start(
        self, status: int, content_type: str | None,
        headers: list[tuple[str, str]], length: int | None,
    ) -> None:
        h = self._handler
        self._chunked = length is None and h.request_version != "HTTP/1.0"
        if self._chunked:
            h.protocol_version = "HTTP/1.1"  # chunked needs an HTTP/1.1 status line
        h.send_response(status)
        for name, value in headers:
            h.send_header(name, value)
        if content_type:
            h.send_header("Content-Type", content_type)
        if length is not None:
            h.send_header("Content-Length", str(length))
        elif self._chunked:
            h.send_header("Transfer-Encoding", "chunked")
        h.send_header("Connection", "close")
        h.end_headers()

    def write(self, data: bytes) -> None:
        if not data:
            return  # an empty chunk would end a chunked body
        if self._chunked:
            data = b"%x\r\n%s\r\n" % (len(data), data)
        self._handler.wfile.write(data)
        self._handler.wfile.flush()

    def end(self) -> None:
        if self._chunked:
            self._handler.wfile.write(b"0\r\n\r\n")
            self._handler.wfile.flush()
