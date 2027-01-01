"""Admission for ``nova server``: caller first, then a bounded body.

``server.max_body_bytes`` bounds every request body. ``POST /v0/capsules``
keeps its own bound, ``server.ingest.max_upload_bytes`` (``0`` disables it).

The bodies in hand together are bounded too (:mod:`novafabric.server.body_budget`):
uploads by ``server.ingest.max_inflight_upload_bytes``, other bodies by
``server.max_inflight_body_bytes``. One subject's requests may hold three
quarters of either. Routes that need no credential are counted
apart, under the same setting, so their callers cannot use up the others' room.
"""

from __future__ import annotations

from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Scope

from novafabric.serve.admission import (
    ADMITTED_SCOPE_KEY,
    dependency_calls,
    install_admission,
)
from novafabric.serve.body_limits import BodyLimitMiddleware, BodyTooLargeError
from novafabric.server import ingest
from novafabric.server.auth import LOCAL_AUTH, AuthContext, verify_token
from novafabric.server.body_budget import (
    BodyBudget,
    BodyBudgetMiddleware,
    BodyBusyError,
    BodyStalledError,
)
from novafabric.server.config import ServerConfig
from novafabric.server.errors import error_response
from novafabric.server.local_token import LOCAL_ADMIN_SUBJECT
from novafabric.server.rbac import check_role
from novafabric.server.routes.capsules import upload_capsule
from novafabric.server.routes.scim import require_scim_token

__all__ = ["install_server_admission"]

#: Room for multipart framing around an upload sent without a ``Content-Length``,
#: where the file itself is counted against its cap as it is read.
_UPLOAD_FRAMING_BYTES: Final[int] = 1024 * 1024

#: How the two limits are named in a ``413`` answer.
_BODY_SETTING: Final[str] = "server.max_body_bytes (env NOVAFABRIC_SERVER_MAX_BODY_BYTES)"
_UPLOAD_SETTING: Final[str] = (
    "server.ingest.max_upload_bytes (env NOVAFABRIC_SERVER_INGEST_MAX_UPLOAD_BYTES)"
)
_BODY_BUDGET_SETTING: Final[str] = (
    "server.max_inflight_body_bytes (env NOVAFABRIC_SERVER_MAX_INFLIGHT_BODY_BYTES)"
)
_UPLOAD_BUDGET_SETTING: Final[str] = (
    "server.ingest.max_inflight_upload_bytes "
    "(env NOVAFABRIC_SERVER_INGEST_MAX_INFLIGHT_UPLOAD_BYTES)"
)


async def _bearer(request: Request, route: Any) -> object:
    """The route's authentication, then the roles it requires.

    The roles too are checked before the body is read: a caller the route refuses
    must not get to fill the budget that the callers it serves share.
    """
    auth = await verify_token(request)
    overridden = request.app.dependency_overrides
    for call in dependency_calls(route.dependant):
        minimum = getattr(call, "minimum_role", None)
        if minimum is not None and call not in overridden:
            check_role(request, auth, minimum)
    return auth


async def _scim(request: Request, route: Any) -> object:
    return await require_scim_token(request)


def _caller(admitted: object) -> str | None:
    """The subject a body is counted under, or ``None`` where no share applies.

    The local token, and no authentication at all, do not tell one caller from
    another: a share would only shrink the total for all of them.
    """
    if not isinstance(admitted, AuthContext) or admitted is LOCAL_AUTH:
        return None
    return None if admitted.subject == LOCAL_ADMIN_SUBJECT else admitted.subject


def _too_large_response(limit: int, setting: str | None) -> JSONResponse:
    return error_response(
        413,
        "payload_too_large",
        f"request body exceeds {limit} bytes; the limit is {setting or _BODY_SETTING}",
        {"limit_bytes": limit},
    )


async def _too_large_handler(request: Request, exc: BodyTooLargeError) -> JSONResponse:
    return _too_large_response(exc.limit, exc.setting)


def _busy_response(refusal: BodyBusyError) -> JSONResponse:
    if refusal.one_caller:
        message = (
            "the server holds as many request body bytes for this caller as it allows; "
            f"retry later; one caller may hold three quarters of {refusal.setting}"
        )
    else:
        message = (
            "the server holds as many request body bytes as it allows; retry later; "
            f"the limit is {refusal.setting}"
        )
    response = error_response(503, "server_busy", message, {"limit_bytes": refusal.limit})
    response.headers.update(refusal.headers or {})
    return response


async def _busy_handler(request: Request, exc: BodyBusyError) -> JSONResponse:
    return _busy_response(exc)


async def _stalled_handler(request: Request, exc: BodyStalledError) -> JSONResponse:
    return error_response(
        503,
        "body_stalled",
        f"no part of the request body arrived for {exc.idle_s:.0f} s; send it again",
    )


def _needs_credential(route: Any) -> bool:
    dependant = getattr(route, "dependant", None)
    return dependant is not None and any(
        call in (verify_token, require_scim_token) for call in dependency_calls(dependant)
    )


def install_server_admission(app: FastAPI, config: ServerConfig) -> None:
    """Check the credential first, and bound the body of every request."""
    bodies = BodyBudget(config.max_inflight_body_bytes, _BODY_BUDGET_SETTING)
    anonymous = BodyBudget(config.max_inflight_body_bytes, _BODY_BUDGET_SETTING)
    uploads = BodyBudget(config.ingest.max_inflight_upload_bytes, _UPLOAD_BUDGET_SETTING)

    def bound(inner: ASGIApp, scope: Scope, route: Any) -> ASGIApp:
        limit = reported = config.max_body_bytes
        setting = _BODY_SETTING
        upload = getattr(route, "endpoint", None) is upload_capsule
        budget = uploads if upload else bodies if _needs_credential(route) else anonymous
        # Inside the per-request cap: a body over it is 413, busy or not.
        counted = BodyBudgetMiddleware(
            inner,
            budget=budget,
            refusal=_busy_response,
            # The framework reads a declared body before anything of the route's
            # runs; without one, only the handler can be the reader.
            read_before_handler=getattr(route, "body_field", None) is not None,
            caller=_caller(scope.get(ADMITTED_SCOPE_KEY)),
        )
        if upload:
            # The declared length is refused with the route's own answer.
            ingest.check_content_length(
                Headers(scope=scope).get("content-length"), config.ingest
            )
            if not config.ingest.max_upload_bytes:
                return counted
            reported = config.ingest.max_upload_bytes
            setting = _UPLOAD_SETTING
            limit = reported + _UPLOAD_FRAMING_BYTES
        return BodyLimitMiddleware(
            counted,
            limit=limit,
            reported_limit=reported,
            setting=setting,
            refusal=lambda refusal: _too_large_response(refusal.limit, refusal.setting),
        )

    app.add_exception_handler(BodyTooLargeError, _too_large_handler)  # type: ignore[arg-type]
    app.add_exception_handler(BodyBusyError, _busy_handler)  # type: ignore[arg-type]
    app.add_exception_handler(BodyStalledError, _stalled_handler)  # type: ignore[arg-type]
    install_admission(
        app,
        authenticators={verify_token: _bearer, require_scim_token: _scim},
        bound=bound,
    )
