"""Organization resource — /v0/orgs (ADR-0178 first slice, experimental).

CRUD-lite over the ``organizations`` registry table: POST, GET list, GET one,
DELETE (only when empty). Admin-gated like routes/roles.py. Additive — no
existing route changes; the Postgres metadata-store / RLS layer is untouched
(spec I1/I7).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator

from novafabric._names import checked_name
from novafabric.serve import audit
from novafabric.server import workspace_store
from novafabric.server.auth import AuthContext
from novafabric.server.config import ServerConfig
from novafabric.server.deps import DbPath, get_config
from novafabric.server.errors import (
    ConflictError,
    NotFoundError,
    UnsupportedWithObjectStoreError,
)
from novafabric.server.rbac import Role, require_role
from novafabric.server.read_limits import MAX_LIST_ROWS
from novafabric.server.resource_schemas import (
    DeletedById,
    OrgListResponse,
    OrgResponse,
)
from novafabric.server.route_audit import audited
from novafabric.server.schemas import answers

router = APIRouter(prefix="/orgs", tags=["orgs"])

_SLUG_PATTERN = r"^[a-z0-9][a-z0-9_-]*$"


class CreateOrgRequest(BaseModel):
    slug: str = Field(..., min_length=1, max_length=64, pattern=_SLUG_PATTERN)
    name: str = Field(..., min_length=1, max_length=256)

    @field_validator("name")
    @classmethod
    def _name_is_not_blank(cls, value: str) -> str:
        return checked_name(value)


def _actor_fp(auth: AuthContext) -> str:
    return auth.subject[:8] if auth.subject else "anonymous"


@router.post("", status_code=201, responses=answers(201, OrgResponse, 409, 501))
@audited("create_org")
async def create_org(
    body: CreateOrgRequest,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
    config: Annotated[ServerConfig, Depends(get_config)],
) -> dict[str, Any]:
    """Create an organization (admin only).

    The start-up check (``check_multi_org_shared_store``) refuses to serve more than one
    organization from a capsule store that is not partitioned by organization. This
    applies the same rule while running, so an organization created after the start
    cannot make the server refuse its next restart:

    * capsules in an object store: a single organization only (501);
    * the filesystem store: a second organization needs
      ``i_accept_shared_capsule_store`` (409 ``shared_capsule_store_not_acknowledged``).
    """
    if workspace_store.list_orgs(db_path=db_path, limit=1):
        if config.capsule_store.backend != "filesystem":
            raise UnsupportedWithObjectStoreError(
                "an organization already exists, and an object-store capsule store serves "
                "a single organization only"
            )
        if not config.i_accept_shared_capsule_store:
            raise ConflictError(
                "an organization already exists, and the capsule store is not partitioned "
                "by organization: every organization could list and fetch every other's "
                "capsules. Start the server with --i-accept-shared-capsule-store "
                "(or NOVAFABRIC_SERVER_I_ACCEPT_SHARED_CAPSULE_STORE=1) to allow more than "
                "one, or keep a single organization.",
                code="shared_capsule_store_not_acknowledged",
            )
    try:
        org = workspace_store.create_org(body.slug, body.name, auth.subject, db_path=db_path)
    except workspace_store.SlugConflictError as exc:
        raise ConflictError(str(exc)) from exc
    audit.append(
        action="create_org",
        args={"slug": body.slug, "name": body.name},
        cli_equivalent=f"POST /v0/orgs {body.slug}",
        actor_token_fp=_actor_fp(auth),
        result="ok",
    )
    return {"org": org}


@router.get("", responses=answers(200, OrgListResponse))
async def list_orgs(
    _auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """List all organizations (admin only)."""
    rows = workspace_store.list_orgs(
        db_path=db_path, limit=MAX_LIST_ROWS + 1, for_display=True
    )
    return {"orgs": rows[:MAX_LIST_ROWS], "truncated": len(rows) > MAX_LIST_ROWS}


@router.get("/{org_id}", responses=answers(200, OrgResponse, 404))
async def get_org(
    org_id: str,
    _auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """Fetch one organization (admin only)."""
    org = workspace_store.get_org(org_id, db_path=db_path)
    if org is None:
        raise NotFoundError(f"organization {org_id!r} not found")
    return {"org": org}


@router.delete("/{org_id}", responses=answers(200, DeletedById, 404, 409))
@audited("delete_org")
async def delete_org(
    org_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """Delete an empty organization (admin only).

    404 if unknown; 409 if it still contains workspaces or memberships.
    """
    try:
        workspace_store.delete_org(org_id, db_path=db_path)
    except workspace_store.UnknownScopeError as exc:
        raise NotFoundError(str(exc.args[0])) from exc
    except workspace_store.ScopeNotEmptyError as exc:
        raise ConflictError(str(exc)) from exc
    audit.append(
        action="delete_org",
        args={"org_id": org_id},
        cli_equivalent=f"DELETE /v0/orgs/{org_id}",
        actor_token_fp=_actor_fp(auth),
        result="ok",
    )
    return {"ok": True, "id": org_id}
