"""What ``nova serve`` tells a caller who has shown no credential.

``/api/health`` answers anyone ``ok`` and ``version``; its detail, and on a
shared server ``/api/openapi.json``, need a credential that may read.
"""

from __future__ import annotations

from typing import Final

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from novafabric.serve import authz
from novafabric.serve.auth import extract_bearer

__all__ = ["OpenAPIGuard", "may_read", "may_see_paths"]

_OPENAPI_PATH: Final = "/api/openapi.json"


def may_read(authorization: str | None, server_token: str) -> bool:
    """True when ``Authorization`` carries a credential that satisfies ``read``."""
    return _satisfies(authorization, server_token, authz.Scope.read)


def may_see_paths(authorization: str | None, server_token: str) -> bool:
    """True for the ``admin`` scope, on a route where no dependency records one."""
    return _satisfies(authorization, server_token, authz.Scope.admin)


def _satisfies(authorization: str | None, server_token: str, required: authz.Scope) -> bool:
    candidate = extract_bearer(authorization)
    if candidate is None:
        return False
    resolved = authz.resolve_scope(candidate, server_token=server_token)
    if resolved is None:
        return False
    held = resolved[1]
    return held is not None and authz.satisfies(held, required)


class OpenAPIGuard:
    """401 for the API document without a credential.

    Middleware, because FastAPI serves that document from a plain route that no
    dependency runs on.
    """

    def __init__(self, app: ASGIApp, *, server_token: str) -> None:
        self.app = app
        self.server_token = server_token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # endswith: the path may still carry a root_path prefix.
        if (
            scope["type"] == "http"
            and scope["path"].rstrip("/").endswith(_OPENAPI_PATH)
            and not may_read(Headers(scope=scope).get("authorization"), self.server_token)
        ):
            refused = JSONResponse(
                status_code=401, content={"detail": "missing or invalid token"}
            )
            await refused(scope, receive, send)
            return
        await self.app(scope, receive, send)
