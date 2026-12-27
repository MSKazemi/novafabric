"""Open and end a browser session (see :mod:`novafabric.serve.browser_session`).

``POST /api/session`` takes the single-use ticket of a ``nova serve`` link, or an
``Authorization: Bearer`` token, and answers with the session cookie and the page
key that must accompany it. ``DELETE /api/session`` ends the session and clears
the cookie; it needs that key. Its answer also asks the browser to empty its cache for
this origin (``Clear-Site-Data``). Both routes need the same proof of a same-origin
page as any cookie request.

An address with too many refused sign-ins gets 429 and ``Retry-After``. A token is
then not looked at, so that a right guess is not told apart from a wrong one. A link
ticket still is: it cannot be guessed, so a fresh link always signs in.

A router, not inline routes: ``serve/app.py``'s inline-route count is frozen.
"""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from novafabric.serve import audit
from novafabric.serve.auth import extract_bearer
from novafabric.serve.browser_session import (
    SESSION_HEADER,
    SESSION_PATH,
    SESSION_TTL_S,
    BrowserSessions,
    SessionRefusedError,
    cookie_name,
    from_own_page,
    record_refused_sign_in,
    session_cookie,
)
from novafabric.serve.documented_refusals import documented_refusals
from novafabric.serve.mutation_audit import unrecorded
from novafabric.serve.sign_in_limit import source_of

_NO_STORE = {"Cache-Control": "private, no-store"}
# Polled reads may be kept for a few seconds of freshness, and stay on disk after that.
# A sign-out asks the browser to drop them: they hold what the session could read.
_SIGNED_OUT = {**_NO_STORE, "Clear-Site-Data": '"cache"'}
_NOT_OWN_PAGE = "not a same-origin dashboard request"
_TOO_MANY = "too many refused sign-ins from this address"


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
        raise HTTPException(status_code=403, detail=_NOT_OWN_PAGE)


def _is_https(request: Request) -> bool:
    """TLS here, or at a trusted proxy: uvicorn then sets the scheme itself."""
    return request.url.scheme == "https"


def build_browser_session_router(sessions: BrowserSessions) -> APIRouter:
    """Build the session router."""
    router = APIRouter(tags=["session"])
    guard = sessions.sign_in_guard

    def too_many(source: str, method: str, wait: int) -> HTTPException:
        if guard.refused_over_limit(source):
            record_refused_sign_in(method, _TOO_MANY)
        return HTTPException(
            status_code=429,
            detail=f"{_TOO_MANY}; try again later",
            headers={"Retry-After": str(wait)},
        )

    @router.post(
        SESSION_PATH,
        operation_id="dashboardOpenSession",
        responses={200: {"model": SessionResponse}, **documented_refusals(429)},
        response_model=None,
    )
    async def open_session(
        request: Request,
        body: SessionRequest,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        """Exchange a link ticket, or a Bearer token, for the session cookie."""
        source = source_of(request.client.host if request.client else None)
        token = extract_bearer(authorization)
        method = "link" if token is None else "token"
        if not from_own_page(request.headers):
            if guard.refused_foreign(source):
                record_refused_sign_in(method, _NOT_OWN_PAGE)
            raise HTTPException(status_code=403, detail=_NOT_OWN_PAGE)
        # No await from here to the count, so requests in flight cannot pass the limit.
        wait = guard.retry_after(source)
        if wait and method == "token":
            raise too_many(source, method, wait)
        try:
            if token is None:
                token = sessions.redeem_link_ticket(body.ticket or "")
            # A sign-in goes on without its record, and the answer says so.
            with audit.keeping_answers() as lost:
                session_id, page_key = sessions.open(
                    token, page_key=request.headers[SESSION_HEADER], method=method
                )
        except SessionRefusedError as exc:
            if wait:
                raise too_many(source, method, wait) from None
            if guard.refused(source):
                record_refused_sign_in(method, str(exc))
            raise HTTPException(status_code=401, detail=str(exc)) from None
        opened = SessionResponse(expires_in=int(SESSION_TTL_S), page_key=page_key)
        answer = opened.model_dump()
        response = JSONResponse(content=unrecorded(answer) if lost else answer, headers=_NO_STORE)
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
        with audit.keeping_answers() as lost:
            ended = sessions.end(session_id, request.headers[SESSION_HEADER])
        if not ended:
            raise HTTPException(status_code=403, detail="not this session's page key")
        answer = {"ok": True}
        response = JSONResponse(
            content=unrecorded(answer) if lost else answer, headers=_SIGNED_OUT
        )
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
