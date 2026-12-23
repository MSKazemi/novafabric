"""Mint a single-use ticket for one live stream.

``POST /api/stream-ticket`` (``read`` scope) is authenticated by the
``Authorization: Bearer`` header, like any other route. The ticket it returns
opens one stream once, within about half a minute, in the URL's ``?ticket=``
(see :mod:`novafabric.serve.stream_auth`).

A router, not an inline route: ``serve/app.py``'s inline-route count is frozen.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from novafabric.serve.auth import extract_bearer
from novafabric.serve.browser_session import SESSION_SCOPE_KEY
from novafabric.serve.stream_auth import (
    ScopeRequiredError,
    StreamAuth,
    StreamRefusedError,
)


class StreamTicketRequest(BaseModel):
    """Which stream the ticket is for."""

    stream: Literal["runs", "metrics", "topology", "tv5"]


class StreamTicketResponse(BaseModel):
    """A ticket for one connection to one stream."""

    ticket: str
    stream: str
    expires_in: int
    """Seconds until the ticket stops being accepted."""


def build_stream_tickets_router(
    verify_token: Callable[..., Any], *, stream_auth: StreamAuth
) -> APIRouter:
    """Build the ticket-minting router."""
    router = APIRouter(tags=["streams"])

    @router.post(
        "/api/stream-ticket",
        operation_id="dashboardMintStreamTicket",
        responses={200: {"model": StreamTicketResponse}},
        response_model=None,
        dependencies=[Depends(verify_token)],
    )
    async def mint_stream_ticket(
        body: StreamTicketRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        """Mint a single-use ticket for one live stream.

        Pass it as ``?ticket=`` to the stream: once, within ``expires_in``
        seconds. ``runs`` and ``metrics`` streams end when the issued token that
        minted the ticket is revoked or expires. ``topology`` and ``tv5`` need the
        server token or an issued token that holds ``read`` (403 otherwise).
        """
        try:
            ticket = stream_auth.mint_ticket(
                body.stream,
                extract_bearer(authorization) or "",
                session=request.scope.get(SESSION_SCOPE_KEY),
            )
        except ScopeRequiredError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from None
        except StreamRefusedError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from None
        result = StreamTicketResponse(
            ticket=ticket, stream=body.stream, expires_in=int(stream_auth.tickets.ttl_s)
        )
        # The body carries a credential: never cache it.
        return JSONResponse(
            content=result.model_dump(), headers={"Cache-Control": "private, no-store"}
        )

    return router
