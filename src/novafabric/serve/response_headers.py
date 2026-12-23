"""Browser security and cache headers of ``nova serve`` and ``nova server``.

One pure ASGI middleware, added so that it wraps the app's other middlewares: a refusal
built by any of them carries the same headers as a route's answer. A header the answer
already sets keeps its value.

An unhandled exception is answered outside every app middleware, so that 500 has none of
these.
"""

from __future__ import annotations

from typing import Final

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from novafabric.serve import csp as _csp
from novafabric.serve.auth import is_localhost_host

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
        request = Headers(scope=scope)
        credentialed = any(name in request for name in CREDENTIAL_HEADERS)
        host = request.get("host")
        # Over TLS (here or at a trusted proxy) only. Never for a loopback name: a
        # browser applies it to the name on every port, plain HTTP services included.
        hsts = scope.get("scheme") == "https" and not is_localhost_host(host)

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                self._apply(MutableHeaders(scope=message), credentialed=credentialed, hsts=hsts)
            await send(message)

        await self.app(scope, receive, with_headers)

    def _apply(self, headers: MutableHeaders, *, credentialed: bool, hsts: bool) -> None:
        headers.setdefault("Content-Security-Policy", self.content_security_policy)
        for name, value in SECURITY_HEADERS.items():
            headers.setdefault(name, value)
        # An HTML page names the hashed files of one build. Without this the static mount
        # sends only validators, and a browser may keep an old page after an upgrade and
        # ask for files the new release no longer holds. The hashed files are not touched.
        if headers.get("content-type", "").startswith("text/html"):
            headers.setdefault("Cache-Control", "no-cache")
        # Evidence read with a credential is not written to a browser's disk cache.
        if credentialed:
            headers.setdefault("Cache-Control", "private, no-store")
        if hsts:
            headers.setdefault("Strict-Transport-Security", HSTS_VALUE)
