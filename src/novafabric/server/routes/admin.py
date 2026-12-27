"""Admin resource — /v0/admin.

Implements:
  POST /v0/admin/flush-jwks                          invalidate the in-memory JWKS cache
  POST /v0/admin/offline-tokens/{token_id}/revoke    revoke an offline token in the
                                                     server registry (A13)
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends
from fastapi import Path as PathParam
from pydantic import BaseModel, Field

from novafabric.serve import audit
from novafabric.server.auth import AuthContext
from novafabric.server.deps import DbPath
from novafabric.server.rbac import Role, require_role
from novafabric.server.resource_schemas import (
    FlushJwksResponse,
    RevokedOfflineToken,
)
from novafabric.server.route_audit import actor_of, audited, chained
from novafabric.server.schemas import answers

router = APIRouter(prefix="/admin", tags=["admin"])

#: A token id is the JWT ``jti`` (a UUID for tokens ``issue-token`` mints).
#: Printable, no whitespace or path separators, bounded.
_TOKEN_ID_PATTERN = r"^[A-Za-z0-9._:-]{1,128}$"


class RevokeOfflineTokenRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=1024)


@router.post("/flush-jwks", response_model=None, responses=answers(200, FlushJwksResponse))
@audited("flush_jwks", operation="POST /v0/admin/flush-jwks", takes_access_away=True)
async def flush_jwks(
    _auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
) -> dict[str, Any]:
    """Flush the JWKS cache so the next request re-fetches from the issuer.

    Requires admin role.
    """
    from novafabric.server.auth import flush_jwks_cache

    flush_jwks_cache()
    return {"ok": True, "message": "JWKS cache flushed"}


@router.post(
    "/offline-tokens/{token_id}/revoke",
    response_model=None,
    responses=answers(200, RevokedOfflineToken),
)
@audited(
    "revoke_offline_token", logs=("dashboard", "chained"), takes_access_away=True
)
async def revoke_offline_token(
    token_id: Annotated[str, PathParam(pattern=_TOKEN_ID_PATTERN)],
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
    body: Annotated[RevokeOfflineTokenRequest | None, Body()] = None,
) -> dict[str, Any]:
    """Revoke an offline token (its ``jti``) in this server's registry (admin only).

    Every offline-token request checks this store, so the revocation takes effect
    on the next call even when the server holds only the public key and never
    saw the token issued. Idempotent: revoking again returns 200 and keeps the
    first record (``already_revoked: true``). No issue record is required.
    """
    from novafabric.server import offline_revocations

    reason = body.reason if body is not None else None
    record = offline_revocations.revoke(
        token_id, revoked_by=auth.subject or "anonymous", reason=reason, db_path=db_path
    )
    chained(
        "offline_token.revoke",
        actor=actor_of(auth),
        resource_id=token_id,
        details={"already_revoked": record.already_revoked},
    )
    audit.append(
        action="revoke_offline_token",
        args={"token_id": token_id, "already_revoked": record.already_revoked},
        cli_equivalent=f"POST /v0/admin/offline-tokens/{token_id}/revoke",
        actor_token_fp=actor_of(auth),
        result="ok",
    )
    return {
        "ok": True,
        "token_id": record.token_id,
        "revoked": True,
        "already_revoked": record.already_revoked,
        "revoked_at": record.revoked_at,
    }
