"""API-key resource — /v0/api-keys (ADR-0193 Track 1 slice 2, experimental).

Role-gated CRUD over first-class API keys, mirroring the service-accounts
resource. All mutating routes require the ``admin`` role (``require_role``);
the store (``server/api_keys.py``) holds hash-only secrets and the
hash-chained audit trail (ADR-0193 D5).

- ``POST   /v0/api-keys``               — create (returns the key ONCE)
- ``GET    /v0/api-keys``               — list metadata (never secrets/hashes)
- ``DELETE /v0/api-keys/{key_id}``      — revoke (immediate)
- ``POST   /v0/api-keys/{key_id}/rotate`` — rotate (returns successor ONCE)

Errors use the standard ErrorEnvelope via the shared named exceptions.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, FailFast, Field, field_validator

from novafabric._names import checked_name
from novafabric.server import api_keys
from novafabric.server.auth import AuthContext
from novafabric.server.errors import BadRequestError, NotFoundError
from novafabric.server.key_binding import bound_workspace, enforce_bound_credential
from novafabric.server.rbac import Role, require_role
from novafabric.server.read_limits import MAX_LIST_ROWS
from novafabric.server.resource_schemas import (
    ApiKeyCreated,
    ApiKeyListResponse,
    ApiKeyRevoked,
    ApiKeyRotated,
)
from novafabric.server.route_audit import audited, issued
from novafabric.server.schemas import answers
from novafabric.server.step_up import require_step_up

router = APIRouter(prefix="/api-keys", tags=["api-keys"])


class CreateApiKeyRequest(BaseModel):
    owner: str = Field(..., min_length=1, max_length=256)
    roles: Annotated[list[str], FailFast()] = Field(
        default_factory=lambda: ["reader"], min_length=1
    )
    workspace: str | None = Field(default=None, max_length=256)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)

    @field_validator("owner")
    @classmethod
    def _owner_names_someone(cls, value: str) -> str:
        return checked_name(value)


def _db_path(request: Request) -> Path | None:
    """Resolve the server's configured registry DB path (None → registry default)."""
    configured = getattr(request.app.state.config, "db_path", None)
    return Path(configured) if configured else None


def _with_status(row: dict[str, Any]) -> dict[str, Any]:
    row = dict(row)
    row["status"] = api_keys.key_status(row)
    return row


def _enforce_bound_key(request: Request, auth: AuthContext, key_id: str) -> None:
    """Refuse a workspace-bound key another key outside its workspace."""
    try:
        workspace = api_keys.key_workspace(key_id, db_path=_db_path(request))
    except api_keys.UnknownKeyError:
        return  # the caller's 404
    enforce_bound_credential(request, auth, workspace)


@router.post(
    "",
    status_code=201,
    responses=answers(201, ApiKeyCreated, 400),
    dependencies=[Depends(require_step_up("role.assign"))],
)
@audited("api_key.create", logs=("chained",))
async def create_api_key(
    body: CreateApiKeyRequest,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
) -> dict[str, Any]:
    """Create an API key (admin only). The key is returned ONCE and never stored."""
    enforce_bound_credential(request, auth, body.workspace)
    try:
        key, record = api_keys.create_key(
            body.owner,
            body.roles,
            actor=auth.subject,
            workspace=body.workspace,
            expires_in_days=body.expires_in_days,
            db_path=_db_path(request),
        )
    except (api_keys.InvalidRoleError, api_keys.BlankWorkspaceError) as exc:
        raise BadRequestError(str(exc)) from exc

    made, db_path = record["key_id"], _db_path(request)
    issued(
        lambda: api_keys.revoke_key(made, actor=auth.subject, db_path=db_path),
        done="the new key was revoked before anyone got it",
        remedy=f"revoke it with DELETE /v0/api-keys/{made}",
        key_id=made,
    )
    return {
        "key": key,
        "api_key": record,
        "note": "Store this key now — it is shown only once and never persisted.",
    }


@router.get("", responses=answers(200, ApiKeyListResponse, 422))
async def list_api_keys(
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
) -> dict[str, Any]:
    """List API keys (admin only) — metadata only, never secrets or hashes."""
    binding = bound_workspace(request, auth)
    found = api_keys.list_keys(
        db_path=_db_path(request), workspace=binding, limit=MAX_LIST_ROWS + 1
    )
    rows = [_with_status(r) for r in found[:MAX_LIST_ROWS]]
    return {"api_keys": rows, "total": len(rows), "truncated": len(found) > MAX_LIST_ROWS}


@router.delete("/{key_id}", responses=answers(200, ApiKeyRevoked, 404))
@audited("api_key.revoke", logs=("chained",), takes_access_away=True)
async def revoke_api_key(
    key_id: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
) -> dict[str, Any]:
    """Revoke an API key by key_id (admin only) — effective on the next request."""
    _enforce_bound_key(request, auth, key_id)
    try:
        api_keys.revoke_key(key_id, actor=auth.subject, db_path=_db_path(request))
    except api_keys.UnknownKeyError as exc:
        raise NotFoundError(f"API key {key_id!r} not found") from exc
    return {"ok": True, "key_id": key_id, "revoked": True}


@router.post(
    "/{key_id}/rotate",
    status_code=201,
    responses=answers(201, ApiKeyRotated, 400, 404, 422),
    dependencies=[Depends(require_step_up("role.assign"))],
)
@audited("api_key.rotate", logs=("chained",))
async def rotate_api_key(
    key_id: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
) -> dict[str, Any]:
    """Rotate an API key (admin only). The successor is returned ONCE.

    Both keys stay valid for the bounded overlap window; the predecessor
    auto-revokes at verify time once the window elapses (ADR-0193 D3).
    """
    _enforce_bound_key(request, auth, key_id)
    try:
        key, record = api_keys.rotate_key(
            key_id, actor=auth.subject, db_path=_db_path(request)
        )
    except api_keys.UnknownKeyError as exc:
        raise NotFoundError(f"API key {key_id!r} not found") from exc
    except (api_keys.RevokedKeyError, api_keys.RotateOverlapError) as exc:
        raise BadRequestError(str(exc)) from exc

    successor, db_path = record["key_id"], _db_path(request)
    issued(
        lambda: api_keys.undo_rotation(key_id, successor, actor=auth.subject, db_path=db_path),
        done="the rotation was undone: the old key works as before and the new one is revoked",
        remedy=f"revoke it with DELETE /v0/api-keys/{successor}; the old key {key_id} still "
        "expires at the end of the overlap window",
        key_id=successor,
        rotated_from=key_id,
    )
    return {
        "key": key,
        "api_key": record,
        "overlap_seconds": record["rotate_overlap_seconds"],
        "rotate_expires_at": record["rotate_expires_at"],
        "note": "Store this successor key now — it is shown only once.",
    }
