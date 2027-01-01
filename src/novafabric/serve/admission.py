"""Check the credential first, then let the request be read.

:func:`install_admission` wraps the app's router: it finds the route a request
will reach, runs that route's authentication (the same callable the route
depends on) and only then lets routing continue. The wrapper sits inside the
app's exception handling, so a refusal is rendered exactly as the dependency
would have rendered it, and every middleware still sees the answer.

The route's dependencies run as usual; this adds no permission and
removes none. A route added after installation is covered too. A request
answered here never reaches the router, so the matched route is recorded in the
scope first: metrics and traces label it like any other.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.routing import iter_route_contexts
from starlette.routing import Match
from starlette.types import ASGIApp, Receive, Scope, Send

from novafabric._route_params import plain_template
from novafabric.serve import authz

__all__ = [
    "ADMITTED_SCOPE_KEY",
    "Admission",
    "dependency_calls",
    "install_admission",
    "install_serve_admission",
]

#: Where the scope keeps what the authenticator returned, for :data:`Bound` to read.
ADMITTED_SCOPE_KEY: Final[str] = "nova.admitted"

#: Methods no route reads a body for.
_BODILESS_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})

#: ``(request, route)`` for the matched route; raises the route's own refusal.
Authenticator = Callable[[Request, Any], Awaitable[object]]
#: Returns the app to continue with for this request, e.g. one bounding its body.
Bound = Callable[[ASGIApp, Scope, Any], ASGIApp]


def _declares_body(scope: Scope) -> bool:
    return any(name in (b"content-length", b"transfer-encoding") for name, _ in scope["headers"])


def dependency_calls(dependant: Any) -> Iterator[Callable[..., Any]]:
    """Every callable a route's dependency tree calls."""
    for sub in dependant.dependencies:
        if sub.call is not None:
            yield sub.call
        yield from dependency_calls(sub)


class Admission:
    """ASGI wrapper around an app's router; see the module docstring."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        fastapi_app: FastAPI,
        authenticators: Mapping[Callable[..., Any], Authenticator],
        bound: Bound | None = None,
    ) -> None:
        self.app = app
        self.fastapi_app = fastapi_app
        self.authenticators = authenticators
        self.bound = bound

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        route: Any = None
        reads_body = scope["method"] not in _BODILESS_METHODS
        if reads_body or _declares_body(scope):
            route, path_params = self._match(scope)
            if route is not None:
                # The full template; the router replaces it when it dispatches.
                scope["route"] = route
                if reads_body:
                    scope[ADMITTED_SCOPE_KEY] = await self._authenticate(
                        Request({**scope, "path_params": path_params}), route
                    )
        app = self.app if self.bound is None else self.bound(self.app, scope, route)
        await app(scope, receive, send)

    def _match(self, scope: Scope) -> tuple[Any, dict[str, Any]]:
        """The first route that fully matches, in the router's own order."""
        for route in iter_route_contexts(self.fastapi_app.router.routes):
            match, child_scope = route.matches(scope)
            if match is Match.FULL:
                return route, child_scope.get("path_params", {})
        return None, {}

    async def _authenticate(self, request: Request, route: Any) -> object:
        dependant = getattr(route, "dependant", None)
        if dependant is None:  # a mount or a plain Starlette route
            return None
        overridden = self.fastapi_app.dependency_overrides
        for call in dependency_calls(dependant):
            authenticate = self.authenticators.get(call)
            if authenticate is not None and call not in overridden:
                return await authenticate(request, route)
        return None


def install_admission(
    app: FastAPI,
    *,
    authenticators: Mapping[Callable[..., Any], Authenticator],
    bound: Bound | None = None,
) -> None:
    """Wrap *app*'s router so the credential is checked first."""
    app.router.middleware_stack = Admission(
        app.router.middleware_stack,
        fastapi_app=app,
        authenticators=authenticators,
        bound=bound,
    )


def install_serve_admission(app: FastAPI, verify_token: Callable[..., Any]) -> None:
    """``nova serve``: run its ``verify_token`` first.

    Only for routes ADR-0228 classifies as needing a credential: an unclassified
    route keeps being denied by the scope dependency (D3).
    """

    async def authenticate(request: Request, route: Any) -> object:
        required = authz.effective_scope(
            request.method, plain_template(route.original_route.path), request.path_params
        )
        if required is None or required is authz.Scope.public:
            return None
        return verify_token(
            t=request.query_params.get("token"),
            authorization=request.headers.get("authorization"),
        )

    install_admission(app, authenticators={verify_token: authenticate})
