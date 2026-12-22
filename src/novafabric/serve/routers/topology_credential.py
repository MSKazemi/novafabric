"""Mint a short-lived, read-only token for a topology viewer on another origin.

``POST /api/topology/credential`` needs the server token or an ``admin`` token
(the route scope), so a viewer token cannot mint or renew itself. The token is
returned once and lives :data:`TOPOLOGY_CREDENTIAL_TTL_S` seconds.

A router, not an inline route: ``serve/app.py``'s inline-route count is frozen.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from novafabric.serve import audit, token_store
from novafabric.serve.link_files import TOPOLOGY_VIEWER_LABEL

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


def build_topology_credential_router(verify_token: Callable[..., Any]) -> APIRouter:
    """Build the viewer-token router."""
    router = APIRouter(tags=["topology"])

    @router.post(
        "/api/topology/credential",
        operation_id="dashboardMintTopologyCredential",
        responses={200: {"model": TopologyCredentialResponse}},
        response_model=None,
    )
    async def mint_topology_credential(
        actor_fp: str = Depends(verify_token),
    ) -> JSONResponse:
        """Mint a short-lived, read-only token for a topology viewer on another origin."""
        new_token = secrets.token_urlsafe(32)
        record = token_store.issue(
            TOPOLOGY_CREDENTIAL_LABEL,
            new_token,
            "read",
            ttl_s=TOPOLOGY_CREDENTIAL_TTL_S,
        )
        audit.append(
            action="issue_topology_credential",
            args={"scope": record["scope"], "expires_at": record["expires_at"]},
            cli_equivalent="",
            actor_token_fp=actor_fp,
            extra={"fingerprint": record["fingerprint"]},
        )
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
