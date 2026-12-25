"""Open and end a browser session (see :mod:`novafabric.serve.browser_session`).

``POST /api/session`` takes the single-use ticket of a ``nova serve`` link, or an
``Authorization: Bearer`` token, and answers with the session cookie and the page
key that must accompany it. ``DELETE /api/session`` ends the session and clears
the cookie; it needs that key. Both routes need the same proof of a same-origin
page as any cookie request.

A router, not inline routes: ``serve/app.py``'s inline-route count is frozen.
"""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from novafabric.serve.auth import extract_bearer
from novafabric.serve.browser_session import (
    SESSION_HEADER,
    SESSION_PATH,
    SESSION_TTL_S,
    BrowserSessions,
    SessionRefusedError,
    cookie_name,
    from_own_page,
    session_cookie,
)

_NO_STORE = {"Cache-Control": "private, no-store"}


class SessionRequest(BaseModel):
    """What opens the session when there is no ``Authorization`` header."""

    ticket: str | None = Field(default=None, max_length=128)


class SessionResponse(BaseModel):
    """The session that was opened; its id travels only in the cookie."""

    expires_in: int
    """Seconds until the session ends."""

    page_key: str
    """To be sent as ``X-Nova-Session`` with the cookie; never put it in a URL."""


class SessionClosedResponse(BaseModel):
    """The cookie's session is over (also when there was none)."""

    ok: bool


def _require_own_page(request: Request) -> None:
    if not from_own_page(request.headers):
        raise HTTPException(status_code=403, detail="not a same-origin dashboard request")


def _is_https(request: Request) -> bool:
    """TLS here, or at a trusted proxy: uvicorn then sets the scheme itself."""
    return request.url.scheme == "https"


def build_browser_session_router(sessions: BrowserSessions) -> APIRouter:
    """Build the session router."""
    router = APIRouter(tags=["session"])

    @router.post(
        SESSION_PATH,
        operation_id="dashboardOpenSession",
        responses={200: {"model": SessionResponse}},
        response_model=None,
    )
    async def open_session(
        request: Request,
        body: SessionRequest,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        """Exchange a link ticket, or a Bearer token, for the session cookie."""
        _require_own_page(request)
        try:
            token = extract_bearer(authorization)
            if token is None:
                token = sessions.redeem_link_ticket(body.ticket or "")
            session_id, page_key = sessions.open(
                token, page_key=request.headers[SESSION_HEADER]
            )
        except SessionRefusedError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from None
        opened = SessionResponse(expires_in=int(SESSION_TTL_S), page_key=page_key)
        response = JSONResponse(content=opened.model_dump(), headers=_NO_STORE)
        response.set_cookie(
            cookie_name(request.headers),
            session_id,
            path="/",
            secure=_is_https(request),
            httponly=True,
            samesite="strict",
        )
        return response

    @router.delete(
        SESSION_PATH,
        operation_id="dashboardCloseSession",
        responses={200: {"model": SessionClosedResponse}},
        response_model=None,
    )
    async def close_session(request: Request) -> JSONResponse:
        """End the page's session, also when its cookie is an older one or gone."""
        _require_own_page(request)
        session_id = session_cookie(request.headers) or ""
        if not sessions.end(session_id, request.headers[SESSION_HEADER]):
            raise HTTPException(status_code=403, detail="not this session's page key")
        response = JSONResponse(content={"ok": True}, headers=_NO_STORE)
        if sessions.has(session_id):  # another tab's sign-in, which stays
            return response
        response.delete_cookie(
            cookie_name(request.headers),
            path="/",
            secure=_is_https(request),
            httponly=True,
            samesite="strict",
        )
        return response

    return router
