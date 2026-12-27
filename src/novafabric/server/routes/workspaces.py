"""Workspace resource — /v0/workspaces (ADR-0178 first slice, experimental).

CRUD-lite over the ``workspaces`` registry table plus workspace-scoped
membership grant/revoke. Admin-gated like routes/roles.py. Workspace access
control is application-enforced scoping only — ``tenant_id`` remains the sole
database-enforced (RLS) isolation key (spec I1/I2).
"""

from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator

from novafabric import _route_params  # noqa: F401 — registers {…:name}
from novafabric._names import checked_name
from novafabric.serve import audit
from novafabric.server import workspace_store
from novafabric.server.auth import AuthContext
from novafabric.server.deps import DbPath
from novafabric.server.errors import ConflictError, NotFoundError
from novafabric.server.rbac import Role, require_role
from novafabric.server.read_limits import MAX_LIST_ROWS
from novafabric.server.resource_schemas import (
    DeletedById,
    MembershipGranted,
    MembershipRevoked,
    WorkspaceCreated,
    WorkspaceListResponse,
    WorkspaceResponse,
)
from novafabric.server.route_audit import actor_of, audited, chained
from novafabric.server.schemas import answers
from novafabric.server.step_up import require_step_up

router = APIRouter(prefix="/workspaces", tags=["workspaces"])

_SLUG_PATTERN = r"^[a-z0-9][a-z0-9_-]*$"


class CreateWorkspaceRequest(BaseModel):
    org_id: str = Field(..., min_length=1, max_length=64)
    slug: str = Field(..., min_length=1, max_length=64, pattern=_SLUG_PATTERN)
    name: str = Field(..., min_length=1, max_length=256)

    @field_validator("name")
    @classmethod
    def _name_is_not_blank(cls, value: str) -> str:
        return checked_name(value)


class MembershipRequest(BaseModel):
    principal: str = Field(..., min_length=1, max_length=256)
    role: str = Field(..., min_length=1, max_length=32)

    @field_validator("principal")
    @classmethod
    def _principal_names_someone(cls, value: str) -> str:
        return checked_name(value)

    @field_validator("role")
    @classmethod
    def _role_in_vocabulary(cls, value: str) -> str:
        if value not in workspace_store.VALID_ROLES:
            raise ValueError(
                f"role {value!r} is not one of the six roles: "
                f"{sorted(workspace_store.VALID_ROLES)}"
            )
        return value


@router.post("", status_code=201, responses=answers(201, WorkspaceCreated, 404, 409))
@audited("create_workspace")
async def create_workspace(
    body: CreateWorkspaceRequest,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """Create a workspace in an organization (admin only)."""
    try:
        ws = workspace_store.create_workspace(
            body.org_id, body.slug, body.name, auth.subject, db_path=db_path
        )
    except workspace_store.UnknownScopeError as exc:
        raise NotFoundError(str(exc.args[0])) from exc
    except workspace_store.SlugConflictError as exc:
        raise ConflictError(str(exc)) from exc
    audit.append(
        action="create_workspace",
        args={"org_id": body.org_id, "slug": body.slug},
        cli_equivalent=f"POST /v0/workspaces {body.slug}",
        actor_token_fp=actor_of(auth),
        result="ok",
    )
    return {"workspace": ws}


@router.get("", responses=answers(200, WorkspaceListResponse))
async def list_workspaces(
    _auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
    org_id: str | None = None,
) -> dict[str, Any]:
    """List workspaces, optionally filtered by org (admin only)."""
    rows = workspace_store.list_workspaces(
        org_id=org_id, db_path=db_path, limit=MAX_LIST_ROWS + 1, for_display=True
    )
    return {"workspaces": rows[:MAX_LIST_ROWS], "truncated": len(rows) > MAX_LIST_ROWS}


@router.get("/{ws_id}", responses=answers(200, WorkspaceResponse, 404))
async def get_workspace(
    ws_id: str,
    _auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """Fetch one workspace with its memberships (admin only).

    At most 10,000 memberships; ``memberships_truncated`` says some are left out.
    """
    ws = workspace_store.get_workspace(ws_id, db_path=db_path)
    if ws is None:
        raise NotFoundError(f"workspace {ws_id!r} not found")
    memberships = workspace_store.list_memberships(
        scope_type="workspace", scope_id=ws_id, db_path=db_path, limit=MAX_LIST_ROWS + 1
    )
    return {
        "workspace": ws,
        "memberships": memberships[:MAX_LIST_ROWS],
        "memberships_truncated": len(memberships) > MAX_LIST_ROWS,
    }


@router.delete("/{ws_id}", responses=answers(200, DeletedById, 404, 409))
@audited("delete_workspace")
async def delete_workspace(
    ws_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """Delete an empty workspace (admin only). 409 if it has memberships."""
    try:
        workspace_store.delete_workspace(ws_id, db_path=db_path)
    except workspace_store.UnknownScopeError as exc:
        raise NotFoundError(str(exc.args[0])) from exc
    except workspace_store.ScopeNotEmptyError as exc:
        raise ConflictError(str(exc)) from exc
    audit.append(
        action="delete_workspace",
        args={"ws_id": ws_id},
        cli_equivalent=f"DELETE /v0/workspaces/{ws_id}",
        actor_token_fp=actor_of(auth),
        result="ok",
    )
    return {"ok": True, "id": ws_id}


@router.post(
    "/{ws_id}/memberships",
    status_code=201,
    dependencies=[Depends(require_step_up("role.assign"))],
    responses=answers(201, MembershipGranted, 404),
)
@audited("grant_membership", logs=("dashboard", "chained"))
async def grant_membership(
    ws_id: str,
    body: MembershipRequest,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """Grant a workspace-scoped role binding (admin only). Idempotent."""
    try:
        added = workspace_store.add_membership(
            body.principal, "workspace", ws_id, body.role, auth.subject, db_path=db_path
        )
    except workspace_store.UnknownScopeError as exc:
        raise NotFoundError(str(exc.args[0])) from exc
    chained(
        "membership.grant",
        actor=actor_of(auth),
        resource_id=body.principal,
        details={"scope_type": "workspace", "scope_id": ws_id, "role": body.role},
    )
    audit.append(
        action="grant_membership",
        args={"ws_id": ws_id, "principal": body.principal, "role": body.role},
        cli_equivalent=f"POST /v0/workspaces/{ws_id}/memberships",
        actor_token_fp=actor_of(auth),
        result="ok",
    )
    return {
        "ok": True,
        "principal": body.principal,
        "scope_type": "workspace",
        "scope_id": ws_id,
        "role": body.role,
        "created": added,
    }


@router.delete(
    "/{ws_id}/memberships/{principal:name}/{role:last}",
    dependencies=[Depends(require_step_up("role.revoke"))],
    responses=answers(200, MembershipRevoked, 404),
)
@audited("revoke_membership", logs=("dashboard", "chained"), takes_access_away=True)
async def revoke_membership(
    ws_id: str,
    principal: str,
    role: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """Revoke a workspace-scoped role binding (admin only). 404 if absent."""
    removed = workspace_store.remove_membership(
        principal, "workspace", ws_id, role, db_path=db_path
    )
    if not removed:
        raise NotFoundError(
            f"no {role!r} membership for {principal!r} in workspace {ws_id!r}"
        )
    chained(
        "membership.revoke",
        actor=actor_of(auth),
        resource_id=principal,
        details={"scope_type": "workspace", "scope_id": ws_id, "role": role},
    )
    audit.append(
        action="revoke_membership",
        args={"ws_id": ws_id, "principal": principal, "role": role},
        cli_equivalent=(
            f"DELETE /v0/workspaces/{ws_id}/memberships/{quote(principal, safe='')}/{role}"
        ),
        actor_token_fp=actor_of(auth),
        result="ok",
    )
    return {"ok": True, "principal": principal, "scope_id": ws_id, "role": role}
