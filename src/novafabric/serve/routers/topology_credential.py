"""Mint a short-lived, read-only token for a topology viewer on another origin.

``POST /api/topology/credential`` needs the server token or an ``admin`` token
(the route scope), so a viewer token cannot mint or renew itself. The token is
returned once and lives :data:`TOPOLOGY_CREDENTIAL_TTL_S` seconds, until the browser
session that asked for it signs out, or until the issued token that asked for it is
revoked.

A router, not an inline route: ``serve/app.py``'s inline-route count is frozen.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from novafabric.serve import audit, token_store
from novafabric.serve import refusal_descriptions as about_refusal
from novafabric.serve.auth import extract_bearer
from novafabric.serve.browser_session import SESSION_SCOPE_KEY, BrowserSessions
from novafabric.serve.link_files import TOPOLOGY_VIEWER_LABEL
from novafabric.serve.mutation_audit import refusal_recorder, withdraw_unrecorded

#: The token a topology viewer on another origin receives instead of the server token.
TOPOLOGY_CREDENTIAL_LABEL = TOPOLOGY_VIEWER_LABEL
TOPOLOGY_CREDENTIAL_TTL_S = 900


class TopologyCredentialResponse(BaseModel):
    """A read-scope token for one topology viewer."""

    token: str
    scope: str
    expires_at: str
    expires_in: int
    """Seconds until the token stops being accepted."""


def build_topology_credential_router(
    verify_token: Callable[..., Any], *, sessions: BrowserSessions
) -> APIRouter:
    """Build the viewer-token router."""
    router = APIRouter(tags=["topology"])
    record_refusal = refusal_recorder(verify_token)

    @router.post(
        "/api/topology/credential",
        operation_id="dashboardMintTopologyCredential",
        responses={200: {"model": TopologyCredentialResponse}},
        response_model=None,
    )
    @record_refusal("issue_topology_credential", about_refusal.on(""))
    async def mint_topology_credential(
        request: Request,
        actor_fp: str = Depends(verify_token),
    ) -> JSONResponse:
        """Mint a short-lived, read-only token for a topology viewer on another origin."""
        new_token = secrets.token_urlsafe(32)
        # An issued token that asks takes its viewer tokens with it when revoked. The
        # server token is not in the store and cannot be revoked. Revoked records
        # count: one revoked since the request was accepted must still be named, so
        # that ``issue`` refuses, not yield a child that nothing would revoke.
        asked_with = extract_bearer(request.headers.get("authorization"))
        parent_digest = token_store.digest(asked_with) if asked_with else None
        if parent_digest and not token_store.was_issued(parent_digest):
            parent_digest = None
        try:
            record = token_store.issue(
                TOPOLOGY_CREDENTIAL_LABEL,
                new_token,
                "read",
                ttl_s=TOPOLOGY_CREDENTIAL_TTL_S,
                parent_digest=parent_digest,
            )
        except token_store.ParentTokenRevoked:
            raise HTTPException(status_code=401, detail="missing or invalid token") from None
        session = request.scope.get(SESSION_SCOPE_KEY)
        if session is not None and not sessions.add_viewer_token(
            session, record["token_digest"], TOPOLOGY_CREDENTIAL_TTL_S
        ):
            token_store.revoke_digest(record["token_digest"])
            raise HTTPException(status_code=401, detail="the browser session has ended")
        audit.append(
            action="issue_topology_credential",
            args={"scope": record["scope"], "expires_at": record["expires_at"]},
            cli_equivalent="",
            actor_token_fp=actor_fp,
            extra={"fingerprint": record["fingerprint"]},
        )
        withdraw_unrecorded(record["token_digest"])
        return JSONResponse(
            content={
                "token": new_token,
                "scope": record["scope"],
                "expires_at": record["expires_at"],
                "expires_in": TOPOLOGY_CREDENTIAL_TTL_S,
            },
            # The body carries a credential: never cache it.
            headers={"Cache-Control": "private, no-store"},
        )

    return router
