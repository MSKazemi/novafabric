"""Service-account resource — /v0/service-accounts (ADR-0178 first slice, experimental).

First-class non-human principals. POST creates the account AND mints an offline
ed25519 token (ADR-0018, ``offline_tokens.issue_token``) bound to subject
``svc:<name>`` — the token is returned exactly once and never stored. Disabling
revokes the token in the server's revocation registry and via the existing
``token_audit`` revocation path (spec I4).

Requires ``NOVAFABRIC_OFFLINE_KEY_PATH`` (the existing offline signing key
secret); without it, token minting is refused with a clear 400.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Annotated, Any

import jwt
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from novafabric.serve import audit
from novafabric.server import workspace_store
from novafabric.server.auth import AuthContext
from novafabric.server.deps import DbPath
from novafabric.server.errors import BadRequestError, ConflictError, NotFoundError
from novafabric.server.key_binding import enforce_bound_credential
from novafabric.server.rbac import Role, require_role
from novafabric.server.read_limits import MAX_LIST_ROWS
from novafabric.server.resource_schemas import (
    ServiceAccountCreated,
    ServiceAccountDisabled,
    ServiceAccountListResponse,
)
from novafabric.server.route_audit import actor_of, audited, chained, issued
from novafabric.server.schemas import answers
from novafabric.server.step_up import require_step_up

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/service-accounts", tags=["service-accounts"])

_NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]*$"


class CreateServiceAccountRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64, pattern=_NAME_PATTERN)
    description: str = Field(default="", max_length=1024)
    expires_in_days: int = Field(default=90, ge=1, le=3650)


def _offline_key_path(request: Request) -> Path:
    key_path = request.app.state.config.offline_key_path
    if not key_path:
        raise BadRequestError(
            "service-account tokens require the offline signing key: set "
            "NOVAFABRIC_OFFLINE_KEY_PATH (ADR-0018) before creating service accounts"
        )
    return Path(key_path)


def _signing_key_path(request: Request) -> Path:
    """The private key to mint with; NOVAFABRIC_OFFLINE_KEY_PATH may name either file (L22).

    A server given only the public key (``<key>.pub`` with no private sibling) can
    verify offline tokens but cannot mint one, and a new keypair is never generated
    over it: every token already issued would stop verifying.
    """
    from novafabric.server.offline_tokens import names_public_key_only, signing_key_path

    key_path = _offline_key_path(request)
    if names_public_key_only(key_path):
        raise BadRequestError(
            "NOVAFABRIC_OFFLINE_KEY_PATH names a public key with no private key next "
            "to it; this server can verify offline tokens but not mint service-account "
            "tokens. Point it at the private signing key to create service accounts."
        )
    return signing_key_path(key_path)


def _take_back_account(
    account_id: str,
    name: str,
    token_id: str | None,
    *,
    failure: str,
    actor: str,
    db_path: Path | None,
) -> None:
    """Remove a new account that got no token, and record which way that went.

    The account is committed first, because its unique name is what refuses a second
    create before a token exists.
    """
    subject = f"{workspace_store.SERVICE_ACCOUNT_SUBJECT_PREFIX}{name}"
    entry: dict[str, Any] = {"subject": subject, "token_id": token_id, "error": failure}
    try:
        workspace_store.delete_service_account(account_id, db_path=db_path)
    except Exception as exc:  # noqa: BLE001 — the caller gets the first failure
        logger.error(
            "service account %s got no token and could not be removed (%s): "
            "disable it with POST /v0/service-accounts/%s/disable",
            account_id,
            type(exc).__name__,
            account_id,
        )
        chained("service_account.create", actor=actor, resource_id=account_id, details=entry)
    else:
        chained(
            "service_account.disable",
            actor=actor,
            resource_id=account_id,
            details={**entry, "withdrawn": True},
        )
    audit.append(
        action="create_service_account",
        args={"name": name, "subject": subject},
        cli_equivalent=f"POST /v0/service-accounts {name}",
        actor_token_fp=actor,
        result="error",
        error=failure,
    )


@router.post(
    "",
    status_code=201,
    dependencies=[Depends(require_step_up("role.assign"))],
    responses=answers(201, ServiceAccountCreated, 400, 409),
)
@audited("create_service_account", logs=("dashboard", "chained"))
async def create_service_account(
    body: CreateServiceAccountRequest,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """Create a service account and mint its offline token (admin only).

    The token is returned ONCE in this response and is not retrievable later.
    It carries no roles of its own — effective roles come from the account's
    workspace/org memberships or global role assignments (ADR-0178 I3).
    """
    from novafabric.server.offline_tokens import generate_keypair, issue_token

    enforce_bound_credential(request, auth, None)  # the token carries no binding
    key_path = _signing_key_path(request)
    if not key_path.exists():
        generate_keypair(key_path)

    try:
        account = workspace_store.create_service_account(
            body.name, body.description, auth.subject, db_path=db_path
        )
    except workspace_store.SlugConflictError as exc:
        raise ConflictError(str(exc)) from exc

    made = account["id"]
    subject = f"{workspace_store.SERVICE_ACCOUNT_SUBJECT_PREFIX}{body.name}"
    token_id: str | None = None
    try:
        token = issue_token(subject, [], body.expires_in_days, key_path)
        token_id = jwt.decode(token, options={"verify_signature": False})["jti"]
        workspace_store.set_service_account_token(made, token_id, db_path=db_path)
    except Exception as exc:
        _take_back_account(
            made,
            body.name,
            token_id,
            failure=type(exc).__name__,
            actor=actor_of(auth),
            db_path=db_path,
        )
        raise
    account["token_jti"] = token_id
    entry = {"subject": subject, "token_id": token_id}

    def withdraw() -> None:
        workspace_store.delete_service_account(made, db_path=db_path)
        # The chain may hold the creation although another record was lost.
        chained(
            "service_account.disable",
            actor=actor_of(auth),
            resource_id=made,
            details={**entry, "withdrawn": True},
        )

    issued(
        withdraw,
        done="the service account was removed and its token discarded",
        remedy=f"disable it with POST /v0/service-accounts/{made}/disable",
        account_id=made,
        token_id=token_id,
    )
    chained("service_account.create", actor=actor_of(auth), resource_id=made, details=entry)

    audit.append(
        action="create_service_account",
        args={"name": body.name, "subject": subject, "token_id": token_id},
        cli_equivalent=f"POST /v0/service-accounts {body.name}",
        actor_token_fp=actor_of(auth),
        result="ok",
    )
    return {
        "service_account": account,
        "subject": subject,
        "token": token,
        "token_id": token_id,
        "note": "Store this token now — it is shown only once and never persisted.",
    }


@router.get("", responses=answers(200, ServiceAccountListResponse))
async def list_service_accounts(
    _auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """List service accounts (admin only). Tokens are never included."""
    rows = workspace_store.list_service_accounts(db_path=db_path, limit=MAX_LIST_ROWS + 1)
    return {"service_accounts": rows[:MAX_LIST_ROWS], "truncated": len(rows) > MAX_LIST_ROWS}


@router.post(
    "/{account_id}/disable", responses=answers(200, ServiceAccountDisabled, 404)
)
@audited(
    "disable_service_account", logs=("dashboard", "chained"), takes_access_away=True
)
async def disable_service_account(
    account_id: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
    db_path: DbPath,
) -> dict[str, Any]:
    """Disable a service account and revoke its outstanding token (admin only).

    The token minted at creation (``token_jti``) is revoked in two places: the
    server registry (``offline_token_revocations``, A13), which every
    offline-token request checks, and the ``token_audit`` file beside the key
    when that file has a record of it. Independently, the disabled flag is
    checked at token verification time (spec I4). Tokens minted for the same
    subject outside this API (``nova server issue-token --subject svc:<name>``)
    are unknown here; the disabled flag still blocks them.
    """
    from novafabric.server import offline_revocations
    from novafabric.server.offline_tokens import revoke_token

    account = workspace_store.get_service_account(account_id, db_path=db_path)
    if account is None:
        raise NotFoundError(f"service account {account_id!r} not found")

    account = workspace_store.disable_service_account(account_id, db_path=db_path)
    token_jti = account["token_jti"]
    # Recorded as soon as it is done: a failure below must not leave it unrecorded.
    chained(
        "service_account.disable",
        actor=actor_of(auth),
        resource_id=account_id,
        details={
            "subject": f"{workspace_store.SERVICE_ACCOUNT_SUBJECT_PREFIX}{account['name']}",
            "token_id": token_jti,
        },
    )

    file_revoked = False
    registry_revoked = False
    if token_jti:
        try:
            offline_revocations.revoke(
                token_jti,
                revoked_by=auth.subject or "anonymous",
                reason="service account disabled",
                db_path=db_path,
            )
            registry_revoked = True
        except (sqlite3.Error, OSError) as exc:
            # The account is already disabled and the flag is checked on every
            # request, so the token stays refused; report the gap, don't 500.
            logger.warning(
                "Could not record service-account token %s in the revocation registry: %s",
                token_jti,
                exc,
            )
    key_path = request.app.state.config.offline_key_path
    if token_jti and key_path:
        try:
            revoke_token(token_jti, Path(key_path))
            file_revoked = True
        except KeyError:
            file_revoked = False  # no audit row (e.g. audit DB moved) — flag stays authoritative
    token_revoked = registry_revoked or file_revoked

    audit.append(
        action="disable_service_account",
        args={
            "account_id": account_id,
            "token_revoked": token_revoked,
            "registry_revoked": registry_revoked,
        },
        cli_equivalent=f"POST /v0/service-accounts/{account_id}/disable",
        actor_token_fp=actor_of(auth),
        result="ok",
    )
    return {
        "ok": True,
        "id": account_id,
        "disabled": True,
        "token_revoked": token_revoked,
    }
