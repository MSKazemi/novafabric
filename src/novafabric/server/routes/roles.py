"""Role-management resource — /v0/admin/roles.

ADR-0060: REST CRUD over role_assignments. Production (OIDC) server mount.

The router is mounted in src/novafabric/server/app.py with the /v0 prefix and
guarded by require_role(Role.admin). The local experimental server
(src/novafabric/serve/app.py) exposes parallel /api/admin/roles endpoints with
verify_token, calling into the same rbac_store helpers below.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from novafabric import _route_params  # noqa: F401 — registers {…:name}
from novafabric._command_line import nova_command
from novafabric._names import checked_name
from novafabric.serve import audit
from novafabric.server import rbac_store
from novafabric.server.auth import AuthContext
from novafabric.server.deps import DbPath
from novafabric.server.rbac import (
    NOT_IN_FORCE_EXPLANATION,
    Role,
    require_role,
    role_assignments_in_force,
)
from novafabric.server.rbac_store import LastAdminError
from novafabric.server.read_limits import MAX_LIST_ROWS
from novafabric.server.resource_schemas import (
    DetailError,
    RoleAssigned,
    RoleListResponse,
    RoleRevoked,
)
from novafabric.server.route_audit import audited
from novafabric.server.schemas import answers
from novafabric.server.step_up import require_step_up

router = APIRouter(prefix="/admin", tags=["admin"])


def _chained_audit(event_value: str, actor: str, subject: str, details: "dict[str, Any]") -> None:
    """ADR-0246 §12.1 fix: the most privileged mutation joins the HASH-CHAINED
    audit log (the dashboard append-only log alone is not tamper-evident).
    Best-effort like every audit writer here — an audit IO failure must not
    turn a completed grant into a 500, but it is logged, never swallowed."""
    import logging

    from novafabric.audit import AuditEventType, AuditLog
    from novafabric.audit._paths import resolve_audit_log_path

    try:
        AuditLog(resolve_audit_log_path()).append(
            event_type=AuditEventType(event_value),
            actor=actor,
            resource_id=subject,
            details=details,
        )
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).exception("chained audit append failed")
        audit.note_lost(event_value, exc)


class AssignRoleRequest(BaseModel):
    subject: str = Field(..., min_length=1, max_length=256)
    role: Role

    @field_validator("subject")
    @classmethod
    def _subject_names_someone(cls, value: str) -> str:
        return checked_name(value)


def _oidc_configured() -> bool:
    return bool(
        os.environ.get("NOVA_OIDC_ISSUER") or os.environ.get("NOVA_OIDC_CLIENT_ID")
    )


def _server_oidc_configured(request: Request) -> bool:
    """The serving app's own OIDC state (YAML ``oidc:``), for the L15 guard input."""
    config = getattr(request.app.state, "config", None)
    oidc = getattr(config, "oidc", None)
    return bool(getattr(oidc, "enabled", False))


def _list_roles_response(db_path: Path | None) -> dict[str, Any]:
    """Build the GET /admin/roles response.

    Adds an `effective_now` flag per assignment so callers can see the gap
    documented in ADR-0060: a row alters live authorization only once the
    ADR-0178 workspace/org model is in use (``rbac.role_assignments_in_force``).
    """
    oidc = _oidc_configured()
    # H6: ``effective_now`` used to be ``not <env var set>``, keyed on env vars
    # server-mode OIDC never reads (it uses YAML ``oidc.issuer_url``), so a stock
    # deployment reported every row effective while ``require_role`` ignored them.
    # It now asks the exact gate ``require_role`` applies.
    in_force = role_assignments_in_force(db_path=db_path)
    assignments = rbac_store.list_assignments(
        db_path=db_path, limit=MAX_LIST_ROWS + 1, for_display=True
    )
    enriched = [{**row, "effective_now": in_force} for row in assignments[:MAX_LIST_ROWS]]
    return {
        "server_mode": oidc,
        "roles": enriched,
        "truncated": len(assignments) > MAX_LIST_ROWS,
        "message": "" if in_force else f"Assignments are not in force: {NOT_IN_FORCE_EXPLANATION}",
    }


@router.get("/roles", responses=answers(200, RoleListResponse))
async def list_roles(
    _auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """List all role assignments (admin only)."""
    return _list_roles_response(db_path)


@router.post(
    "/roles",
    status_code=201,
    dependencies=[Depends(require_step_up("role.assign"))],
    responses=answers(201, RoleAssigned),
)
@audited("assign_role", logs=("dashboard", "chained"))
async def assign_role(
    body: AssignRoleRequest,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """Assign a role to a subject (idempotent). Admin only."""
    rbac_store.assign_role(body.subject, body.role.value, auth.subject, db_path=db_path)
    actor_fp = auth.subject[:8] if auth.subject else "anonymous"
    _chained_audit(
        "role.assign",
        actor=auth.subject or "anonymous",
        subject=body.subject,
        details={"role": body.role.value},
    )
    audit.append(
        action="assign_role",
        args={"subject": body.subject, "role": body.role.value},
        cli_equivalent=nova_command("nova server assign-role", body.subject, body.role.value),
        actor_token_fp=actor_fp,
        result="ok",
    )
    return {
        "ok": True,
        "subject": body.subject,
        "role": body.role.value,
        "assigned_by": auth.subject,
    }


@router.delete(
    "/roles/{subject:name}/{role:last}",
    dependencies=[Depends(require_step_up("role.revoke"))],
    responses={
        200: {"model": RoleRevoked},
        404: {"model": DetailError, "description": "The subject does not hold the role."},
        409: {
            "model": DetailError,
            "description": "Revoking the role would leave no way to administer the server.",
        },
    },
)
@audited("revoke_role", logs=("dashboard", "chained"), takes_access_away=True)
async def revoke_role(
    subject: str,
    role: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """Revoke a role from a subject.

    Returns 404 if the assignment did not exist.
    Returns 409 if revoking would leave the system with no admin path (lockout guard).
    """
    try:
        deleted = rbac_store.revoke_role(
            subject, role, oidc_configured=_server_oidc_configured(request), db_path=db_path
        )
    except LastAdminError as e:
        actor_fp = auth.subject[:8] if auth.subject else "anonymous"
        audit.append(
            action="revoke_role",
            args={"subject": subject, "role": role},
            cli_equivalent=nova_command("nova server revoke-role", subject, role),
            actor_token_fp=actor_fp,
            result="error",
            error=str(e),
        )
        raise HTTPException(status_code=409, detail=str(e)) from e

    actor_fp = auth.subject[:8] if auth.subject else "anonymous"
    if not deleted:
        audit.append(
            action="revoke_role",
            args={"subject": subject, "role": role},
            cli_equivalent=nova_command("nova server revoke-role", subject, role),
            actor_token_fp=actor_fp,
            result="error",
            error="not found",
        )
        raise HTTPException(
            status_code=404, detail=f"no assignment of role {role!r} to {subject!r}"
        )

    _chained_audit(
        "role.revoke",
        actor=auth.subject or "anonymous",
        subject=subject,
        details={"role": role},
    )
    audit.append(
        action="revoke_role",
        args={"subject": subject, "role": role},
        cli_equivalent=nova_command("nova server revoke-role", subject, role),
        actor_token_fp=actor_fp,
        result="ok",
    )
    return {"ok": True, "subject": subject, "role": role}
