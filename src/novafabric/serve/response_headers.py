"""Browser security and cache headers of ``nova serve`` and ``nova server``.

One pure ASGI middleware, added so that it wraps the app's other middlewares: a refusal
built by any of them carries the same headers as a route's answer. A header the answer
already sets keeps its value.

An unhandled exception is answered outside every app middleware (Starlette's
``ServerErrorMiddleware``), so :func:`install_security_headers` also gives the app the
handler that answers it: the same fixed text as Starlette's own, with these headers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from novafabric.serve import csp as _csp
from novafabric.serve.auth import is_localhost_host

if TYPE_CHECKING:
    from fastapi import FastAPI

#: Browser security headers on every response (review frontend-dashboard-01, defence in
#: depth). No plugins, no ``<base>`` hijack, no framing (click-jacking), no MIME
#: sniffing, and no Referer: a link ticket is in the URL until the page removes it (and
#: someone may still type a ``?token=`` link), and a Referer would hand it to any site the
#: dashboard links to. The ``Content-Security-Policy`` here is the base policy; an app
#: gives the middleware a stricter one from :mod:`novafabric.serve.csp`.
SECURITY_HEADERS: Final[dict[str, str]] = {
    "Content-Security-Policy": _csp.BASE_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}

#: One year, this host name only (no ``includeSubDomains``).
HSTS_VALUE: Final = "max-age=31536000"

#: What a request carries when its answer depends on who asked: a token, or the page key
#: of a cookie session. Also the ``Vary`` of a read that a browser may keep.
CREDENTIAL_HEADERS: Final[tuple[str, ...]] = ("Authorization", "X-Nova-Session")


class SecurityHeadersMiddleware:
    """Set the headers above on every HTTP response of the wrapped app."""

    def __init__(self, app: ASGIApp, *, content_security_policy: str) -> None:
        self.app = app
        self.content_security_policy = content_security_policy

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                _apply(scope, MutableHeaders(scope=message), self.content_security_policy)
            await send(message)

        await self.app(scope, receive, with_headers)


def _apply(scope: Scope, headers: MutableHeaders, content_security_policy: str) -> None:
    """Add the headers that the answer to the request in *scope* does not set itself."""
    request = Headers(scope=scope)
    headers.setdefault("Content-Security-Policy", content_security_policy)
    for name, value in SECURITY_HEADERS.items():
        headers.setdefault(name, value)
    # An HTML page names the hashed files of one build. Without this the static mount
    # sends only validators, and a browser may keep an old page after an upgrade and
    # ask for files the new release no longer holds. The hashed files are not touched.
    if headers.get("content-type", "").startswith("text/html"):
        headers.setdefault("Cache-Control", "no-cache")
    # Evidence read with a credential is not written to a browser's disk cache.
    if any(name in request for name in CREDENTIAL_HEADERS):
        headers.setdefault("Cache-Control", "private, no-store")
    # Over TLS (here or at a trusted proxy) only. Never for a loopback name: a
    # browser applies it to the name on every port, plain HTTP services included.
    if scope.get("scheme") == "https" and not is_localhost_host(request.get("host")):
        headers.setdefault("Strict-Transport-Security", HSTS_VALUE)


def install_security_headers(app: FastAPI, *, content_security_policy: str) -> None:
    """Put the headers on every answer of *app*, the 500 of an unhandled exception too.

    Call it after the middlewares whose answers must carry the headers.
    """
    app.add_middleware(SecurityHeadersMiddleware, content_security_policy=content_security_policy)

    async def unhandled(request: Request, _exc: Exception) -> Response:
        # Never the exception's text: it can hold a path or a query. Starlette raises the
        # exception again after this answer, so the server log still has all of it.
        answer = PlainTextResponse("Internal Server Error", status_code=500)
        _apply(request.scope, answer.headers, content_security_policy)
        return answer

    app.add_exception_handler(Exception, unhandled)
