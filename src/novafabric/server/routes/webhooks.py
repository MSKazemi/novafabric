"""Webhook subscription resource — /v0/webhooks (ADR-0205 P1, experimental).

Role-gated CRUD + test ping + delivery log + redeliver, mirroring the
ADR-0193 ``routes/api_keys.py`` shape. RBAC per the spec matrix
(``the private design/spec/webhook-registry-v0.md``): mutations are admin-only; list/get
and the delivery log are admin **or** auditor; the signing secret is returned
exactly once by create and by nothing else.

- ``POST   /v0/webhooks``                         — create (secret shown ONCE)
- ``GET    /v0/webhooks``                         — list (never secrets)
- ``GET    /v0/webhooks/{hook_id}``               — get one
- ``PATCH  /v0/webhooks/{hook_id}``               — update (secret NOT updatable)
- ``DELETE /v0/webhooks/{hook_id}``               — delete
- ``POST   /v0/webhooks/{hook_id}/ping``          — synthetic webhook.ping (202)
- ``GET    /v0/webhooks/{hook_id}/deliveries``    — cursor-paginated log
- ``POST   /v0/webhooks/{hook_id}/deliveries/{delivery_id}/redeliver`` — 202

Ping and redeliver ride the in-process dispatcher (``app.state.
webhook_dispatcher``); while ``server.webhooks.enabled`` is false there is no
dispatcher and both answer 409 (the CRUD registry itself still works).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, FailFast, Field

from novafabric.server import webhooks as store
from novafabric.server.auth import AuthContext
from novafabric.server.errors import BadRequestError, ConflictError, NotFoundError
from novafabric.server.key_binding import bound_workspace, enforce_bound_target
from novafabric.server.pagination import (
    InvalidCursorError,
    clamp_limit,
    encode_cursor,
    parse_cursor,
)
from novafabric.server.rbac import Role, require_role
from novafabric.server.read_limits import MAX_LIST_ROWS
from novafabric.server.resource_schemas import (
    WebhookCreated,
    WebhookDeleted,
    WebhookDeliveryListResponse,
    WebhookListResponse,
    WebhookPinged,
    WebhookRedelivered,
    WebhookResponse,
)
from novafabric.server.route_audit import audited
from novafabric.server.schemas import answers

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

_SECRET_NOTE = (
    "Store this signing secret now — it is shown only once and is never "
    "retrievable over the API."
)


class CreateWebhookRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=2048)
    description: str = Field(default="", max_length=1024)
    event_types: Annotated[list[str], FailFast()] | None = None
    workspace: str | None = Field(default=None, max_length=256)
    disabled: bool = False


class UpdateWebhookRequest(BaseModel):
    url: str | None = Field(default=None, min_length=1, max_length=2048)
    description: str | None = Field(default=None, max_length=1024)
    event_types: Annotated[list[str], FailFast()] | None = None
    workspace: str | None = Field(default=None, max_length=256)
    disabled: bool | None = None
    # Deliberately accepted so the attempt gets the spec's 400 (not a 422):
    # the secret is not updatable — rotation is a P2 slice (ADR-0205 D2).
    secret: str | None = None


def _db_path(request: Request) -> Path | None:
    """Resolve the server's configured registry DB path (None → registry default)."""
    configured = getattr(request.app.state.config, "db_path", None)
    return Path(configured) if configured else None


def _allow_insecure(request: Request) -> bool:
    webhooks_cfg = getattr(request.app.state.config, "webhooks", None)
    return bool(getattr(webhooks_cfg, "allow_insecure_url", False))


def _allow_internal(request: Request) -> bool:
    webhooks_cfg = getattr(request.app.state.config, "webhooks", None)
    return bool(getattr(webhooks_cfg, "allow_internal_targets", False))


def _dispatcher(request: Request) -> Any:
    dispatcher = getattr(request.app.state, "webhook_dispatcher", None)
    if dispatcher is None:
        raise ConflictError(
            "webhook dispatch is disabled (server.webhooks.enabled=false); "
            "the subscription registry is writable but nothing is delivered",
            code="webhooks_disabled",
        )
    return dispatcher


def _served(record: dict[str, Any]) -> dict[str, Any]:
    return {**record, "url": store.mask_url(record["url"])}


def _enforce_bound_hook(request: Request, auth: AuthContext, hook_id: str) -> None:
    """Refuse a workspace-bound key a hook outside its workspace (unknown → 404)."""
    if bound_workspace(request, auth) is None:
        return
    try:
        record = store.get_webhook(hook_id, db_path=_db_path(request))
    except store.UnknownWebhookError as exc:
        raise NotFoundError(f"webhook {hook_id!r} not found") from exc
    enforce_bound_target(request, auth, record["workspace"], "webhook")


@router.post("", status_code=201, responses=answers(201, WebhookCreated, 400))
@audited("webhook.create", logs=("chained",))
async def create_webhook(
    body: CreateWebhookRequest,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
) -> dict[str, Any]:
    """Create a subscription (admin only). The signing secret is returned ONCE."""
    enforce_bound_target(request, auth, body.workspace, "body")
    try:
        secret, record = store.create_webhook(
            body.url,
            actor=auth.subject,
            description=body.description,
            event_types=body.event_types,
            workspace=body.workspace,
            disabled=body.disabled,
            allow_insecure_url=_allow_insecure(request),
            allow_internal_targets=_allow_internal(request),
            db_path=_db_path(request),
            wrapping_backend=store.resolve_wrapping_backend(),
        )
    except (
        store.InvalidWebhookUrlError,
        store.InvalidEventTypeError,
        store.UnknownWorkspaceError,
    ) as exc:
        raise BadRequestError(str(exc)) from exc

    return {"webhook": _served(record), "secret": secret, "note": _SECRET_NOTE}


@router.get("", responses=answers(200, WebhookListResponse, 422))
async def list_webhooks(
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.auditor))],
) -> dict[str, Any]:
    """List subscriptions (admin, auditor) — metadata only, never secrets."""
    binding = bound_workspace(request, auth)
    found = store.list_webhooks(
        db_path=_db_path(request), workspace=binding, limit=MAX_LIST_ROWS + 1
    )
    rows = [_served(row) for row in found[:MAX_LIST_ROWS]]
    return {"webhooks": rows, "total": len(rows), "truncated": len(found) > MAX_LIST_ROWS}


@router.get("/{hook_id}", responses=answers(200, WebhookResponse, 404, 422))
async def get_webhook(
    hook_id: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.auditor))],
) -> dict[str, Any]:
    """Get one subscription (admin, auditor); unknown → 404."""
    _enforce_bound_hook(request, auth, hook_id)
    try:
        return {"webhook": _served(store.get_webhook(hook_id, db_path=_db_path(request)))}
    except store.UnknownWebhookError as exc:
        raise NotFoundError(f"webhook {hook_id!r} not found") from exc


def _only_disables(call: dict[str, Any]) -> bool:
    """True for a change that stops deliveries and does nothing else.

    A null `url` or `description` changes nothing; a null `event_types` or `workspace`
    widens what is delivered.
    """
    body: UpdateWebhookRequest = call["body"]
    widens = body.model_fields_set & {"event_types", "workspace", "secret"}
    return body.disabled is True and body.url is None and body.description is None and not widens


@router.patch("/{hook_id}", responses=answers(200, WebhookResponse, 400, 404, 422))
@audited("webhook.update", logs=("chained",), takes_access_away=_only_disables)
async def update_webhook(
    hook_id: str,
    body: UpdateWebhookRequest,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
) -> dict[str, Any]:
    """Update url/description/event_types/workspace/disabled (admin only).

    The signing secret is NOT updatable (400) — rotate is P2 (ADR-0205 D2).
    """
    _enforce_bound_hook(request, auth, hook_id)
    if "workspace" in body.model_fields_set:
        enforce_bound_target(request, auth, body.workspace, "body")
    if "secret" in body.model_fields_set:
        raise BadRequestError(
            "the signing secret is not updatable; secret rotation with an "
            "overlap window is a planned P2 slice (ADR-0205 D2)"
        )
    fields = body.model_fields_set
    kwargs: dict[str, Any] = {}
    if "url" in fields and body.url is not None:
        kwargs["url"] = body.url
    if "description" in fields and body.description is not None:
        kwargs["description"] = body.description
    if "event_types" in fields:
        kwargs["event_types"] = body.event_types
    if "workspace" in fields:
        kwargs["workspace"] = body.workspace
    if "disabled" in fields and body.disabled is not None:
        kwargs["disabled"] = body.disabled
    try:
        record = store.update_webhook(
            hook_id,
            actor=auth.subject,
            allow_insecure_url=_allow_insecure(request),
            allow_internal_targets=_allow_internal(request),
            db_path=_db_path(request),
            **kwargs,
        )
    except store.UnknownWebhookError as exc:
        raise NotFoundError(f"webhook {hook_id!r} not found") from exc
    except (
        store.InvalidWebhookUrlError,
        store.InvalidEventTypeError,
        store.UnknownWorkspaceError,
    ) as exc:
        raise BadRequestError(str(exc)) from exc
    return {"webhook": _served(record)}


@router.delete("/{hook_id}", responses=answers(200, WebhookDeleted, 404, 422))
@audited("webhook.delete", logs=("chained",), takes_access_away=True)
async def delete_webhook(
    hook_id: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
) -> dict[str, Any]:
    """Delete a subscription (admin only); delivery rows remain until pruned."""
    _enforce_bound_hook(request, auth, hook_id)
    try:
        store.delete_webhook(hook_id, actor=auth.subject, db_path=_db_path(request))
    except store.UnknownWebhookError as exc:
        raise NotFoundError(f"webhook {hook_id!r} not found") from exc
    return {"ok": True, "hook_id": hook_id, "deleted": True}


@router.post(
    "/{hook_id}/ping", status_code=202, responses=answers(202, WebhookPinged, 404, 409, 422)
)
@audited("webhook.ping", logs=("chained",))
async def ping_webhook(
    hook_id: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
) -> dict[str, Any]:
    """Send a synthetic ``webhook.ping`` through the full delivery path (admin)."""
    _enforce_bound_hook(request, auth, hook_id)
    dispatcher = _dispatcher(request)
    try:
        delivery_id = dispatcher.ping(hook_id, requested_by=auth.subject)
    except store.UnknownWebhookError as exc:
        raise NotFoundError(f"webhook {hook_id!r} not found") from exc
    return {"delivery_id": delivery_id}


@router.get(
    "/{hook_id}/deliveries", responses=answers(200, WebhookDeliveryListResponse, 400, 404, 422)
)
async def list_deliveries(
    hook_id: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.auditor))],
    status: Annotated[
        str | None,
        Query(description="Only deliveries in this state; an unknown state matches none."),
    ] = None,
    cursor: str | None = None,
    limit: Annotated[
        int, Query(description="Rows per page. A value outside 1 to 500 is clamped, not refused.")
    ] = 50,
) -> dict[str, Any]:
    """Cursor-paginated delivery-attempt log, newest first (admin, auditor).

    The cursor is parsed strictly (ADR-0206): a malformed, negative or foreign
    cursor is a 400 ``invalid_cursor``. It used to restart silently at
    offset 0, and a negative offset returned the log's tail with a
    ``next_cursor`` that skipped every row before it.
    """
    _enforce_bound_hook(request, auth, hook_id)
    try:
        parsed = parse_cursor(cursor)
    except InvalidCursorError as exc:
        raise BadRequestError(str(exc), code="invalid_cursor") from exc
    if parsed.kind == "keyset":
        raise BadRequestError(
            "cursor does not belong to this listing (delivery cursors are "
            "offset cursors returned as next_cursor)",
            code="invalid_cursor",
        )
    try:
        store.get_webhook(hook_id, db_path=_db_path(request))
    except store.UnknownWebhookError as exc:
        raise NotFoundError(f"webhook {hook_id!r} not found") from exc
    limit = clamp_limit(limit)
    db_path = _db_path(request)
    total = store.count_deliveries(hook_id, status=status, db_path=db_path)
    page = store.list_deliveries(
        hook_id, status=status, db_path=db_path, limit=limit, offset=parsed.offset
    )
    after = parsed.offset + limit
    next_cursor = encode_cursor(after) if after < total else None
    return {"deliveries": page, "next_cursor": next_cursor, "total": total}


@router.post(
    "/{hook_id}/deliveries/{delivery_id}/redeliver",
    status_code=202,
    responses=answers(202, WebhookRedelivered, 404, 409, 422),
)
@audited("webhook.redeliver", logs=("chained",))
async def redeliver(
    hook_id: str,
    delivery_id: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))],
) -> dict[str, Any]:
    """Re-enqueue a terminal-failed delivery (admin). Non-terminal → 409."""
    _enforce_bound_hook(request, auth, hook_id)
    dispatcher = _dispatcher(request)
    try:
        store.get_webhook(hook_id, db_path=_db_path(request))
        dispatcher.redeliver(hook_id, delivery_id, actor=auth.subject)
    except store.UnknownWebhookError as exc:
        raise NotFoundError(f"webhook {hook_id!r} not found") from exc
    except store.UnknownDeliveryError as exc:
        raise NotFoundError(f"delivery {delivery_id!r} not found") from exc
    except store.NotRedeliverableError as exc:
        raise ConflictError(str(exc), code="not_redeliverable") from exc
    return {"ok": True, "delivery_id": delivery_id, "redelivery": True}
