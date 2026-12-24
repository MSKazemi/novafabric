# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Request-time enforcement of the API-key workspace binding (ADR-0294 D2, experimental).

An ADR-0193 API key may carry an ADR-0178 workspace binding. Until now the
binding was attribution only (ADR-0208 metering). With
``server.api_keys.enforce_workspace_binding`` on, a request authenticated by a
**bound** key is refused with 403 when:

- the bound workspace does not exist (``workspace_binding_invalid``) — a
  phantom binding would otherwise attribute usage to an unbudgeted slug (an
  unreadable workspace store is not a missing workspace: 503);
- the request declares a different workspace, via the
  ``X-NovaFabric-Workspace`` header, the ``workspace`` query parameter or a
  ``/v0/workspaces/{ws_id}`` path (``workspace_binding_mismatch``);
- it asks for a credential not bound to the same workspace (API-key create or
  rotate, service-account token; also ``workspace_binding_mismatch``);
- it manages a webhook or API key outside its workspace, or one with no
  workspace (listings show only its own; same code);
- it calls a route that :data:`ROUTE_BINDING` does not open to bound keys
  (``workspace_binding_org_scope``): organization-wide administration, and all
  stored data, which records no workspace. A route with no entry is refused too.

Unbound keys and non-key credentials are untouched. Each refusal is audited to
the house audit log, bounded to one entry per (subject, reason, requested,
operation) per window so a misconfigured client cannot flood it.
"""

from __future__ import annotations

import enum
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NoReturn

from fastapi import Request
from fastapi.responses import JSONResponse

from novafabric.server.auth import AuthContext, registry_check
from novafabric.server.rbac import WORKSPACE_PATH_PARAM

logger = logging.getLogger(__name__)

__all__ = [
    "AUDIT_ACTION",
    "ROUTE_BINDING",
    "WORKSPACE_HEADER",
    "BindingRule",
    "WorkspaceBindingError",
    "bound_workspace",
    "enforce_bound_credential",
    "enforce_bound_target",
    "enforce_key_binding",
    "workspace_binding_handler",
]

#: Optional request header declaring the target workspace (ADR-0294 D2).
WORKSPACE_HEADER = "X-NovaFabric-Workspace"
#: House-audit action recorded for every (window-bounded) refusal.
AUDIT_ACTION = "api_key.binding_refused"

REASON_INVALID = "workspace_binding_invalid"
REASON_MISMATCH = "workspace_binding_mismatch"
#: A route closed to bound keys: refused, never filtered.
REASON_ORG_SCOPE = "workspace_binding_org_scope"

_AUDIT_WINDOW_SECONDS = 60.0
_AUDIT_MAX_KEYS = 10_000


class BindingRule(enum.Enum):
    """Why a route is open to a workspace-bound key."""

    #: Reads and changes nothing that belongs to another workspace.
    OPEN = "open"
    #: Narrows itself to the bound slug, which therefore must name one workspace.
    BY_SLUG = "by_slug"
    #: Names a workspace by id in its path; the path check compares it.
    BY_PATH = "by_path"


#: The binding decision of every route that takes an API key, by method and route
#: template. A :class:`BindingRule` opens the route to bound keys; a string closes
#: it and names the refused operation. **A route that is not listed is refused**,
#: and ``tests/server/test_bound_key_route_binding.py`` fails until it is.
ROUTE_BINDING: Mapping[tuple[str, str], BindingRule | str] = {
    # The server's build and feature flags.
    ("GET", "/v0/version"): BindingRule.OPEN,
    # A new capsule of the caller's own, metered to its workspace.
    ("POST", "/v0/capsules"): BindingRule.OPEN,
    # Keys, hooks and usage record a workspace slug; each route narrows to it.
    ("GET", "/v0/usage"): BindingRule.BY_SLUG,
    ("GET", "/v0/usage/export"): BindingRule.BY_SLUG,
    ("GET", "/v0/api-keys"): BindingRule.BY_SLUG,
    ("POST", "/v0/api-keys"): BindingRule.BY_SLUG,
    ("DELETE", "/v0/api-keys/{key_id}"): BindingRule.BY_SLUG,
    ("POST", "/v0/api-keys/{key_id}/rotate"): BindingRule.BY_SLUG,
    ("GET", "/v0/webhooks"): BindingRule.BY_SLUG,
    ("POST", "/v0/webhooks"): BindingRule.BY_SLUG,
    ("GET", "/v0/webhooks/{hook_id}"): BindingRule.BY_SLUG,
    ("PATCH", "/v0/webhooks/{hook_id}"): BindingRule.BY_SLUG,
    ("DELETE", "/v0/webhooks/{hook_id}"): BindingRule.BY_SLUG,
    ("POST", "/v0/webhooks/{hook_id}/ping"): BindingRule.BY_SLUG,
    ("GET", "/v0/webhooks/{hook_id}/deliveries"): BindingRule.BY_SLUG,
    ("POST", "/v0/webhooks/{hook_id}/deliveries/{delivery_id}/redeliver"): BindingRule.BY_SLUG,
    # The route refuses every bound key itself: the token would carry no binding.
    ("POST", "/v0/service-accounts"): BindingRule.BY_SLUG,
    ("GET", "/v0/workspaces/{ws_id}"): BindingRule.BY_PATH,
    ("DELETE", "/v0/workspaces/{ws_id}/memberships/{principal}/{role}"): BindingRule.BY_PATH,
    # Organization-wide administration.
    ("GET", "/v0/orgs"): "list organizations",
    ("POST", "/v0/orgs"): "create an organization",
    ("GET", "/v0/orgs/{org_id}"): "read an organization",
    ("DELETE", "/v0/orgs/{org_id}"): "delete an organization",
    ("GET", "/v0/workspaces"): "list workspaces",
    ("POST", "/v0/workspaces"): "create a workspace",
    ("DELETE", "/v0/workspaces/{ws_id}"): "delete a workspace",
    # A membership also grants read or write on routes that name no workspace.
    ("POST", "/v0/workspaces/{ws_id}/memberships"): "grant a membership",
    ("GET", "/v0/service-accounts"): "list service accounts",
    ("POST", "/v0/service-accounts/{account_id}/disable"): "disable a service account",
    ("GET", "/v0/admin/roles"): "list roles",
    ("POST", "/v0/admin/roles"): "assign a role",
    ("DELETE", "/v0/admin/roles/{subject}/{role}"): "revoke a role",
    ("POST", "/v0/admin/flush-jwks"): "flush the JWKS cache",
    ("POST", "/v0/admin/offline-tokens/{token_id}/revoke"): "revoke an offline token",
    ("GET", "/metrics"): "read server metrics",
    # Stored data records no workspace, so no part of it can be called the key's own.
    ("GET", "/v0/capsules"): "list capsules",
    ("GET", "/v0/capsules/{run_id}"): "read a capsule",
    ("DELETE", "/v0/capsules/{run_id}"): "delete a capsule",
    ("POST", "/v0/capsules/bulk-delete"): "bulk delete capsules",
    ("POST", "/v0/capsules/{run_id}/scores"): "score a capsule",
    ("GET", "/v0/runs/suggest-register"): "read registration suggestions",
    ("GET", "/v0/assets"): "list assets",
    ("POST", "/v0/assets"): "register an asset",
    ("GET", "/v0/assets/{asset_id}"): "read an asset",
    ("PUT", "/v0/assets/{asset_id}/promote"): "promote an asset",
    ("GET", "/v0/lineage/nodes"): "list lineage nodes",
    ("GET", "/v0/lineage/blast-radius"): "read lineage",
    ("GET", "/v0/lineage/provenance"): "read provenance",
    ("GET", "/v0/lineage/replay-chain"): "read a replay chain",
    ("POST", "/v0/evidence"): "export evidence",
    ("GET", "/v0/evidence/{bundle_id}"): "read an evidence bundle",
    ("GET", "/v0/evidence/{bundle_id}/download"): "download an evidence bundle",
    ("POST", "/v0/replays"): "schedule a replay",
    ("GET", "/v0/replays/{replay_id}"): "read a replay",
    ("DELETE", "/v0/replays/{replay_id}"): "cancel a replay",
    ("GET", "/v0/replays/{replay_id}/events"): "follow a replay",
    ("GET", "/v0/seal/policy"): "read the promotion policy",
    ("GET", "/v0/seal/{capsule_id}/proposals"): "list promotion proposals",
    ("POST", "/v0/seal/{capsule_id}/verify"): "verify promotion approvals",
}


class WorkspaceBindingError(Exception):
    """A bound API key was used outside its workspace (→ 403)."""

    def __init__(self, code: str, message: str, details: dict[str, Any]) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


async def workspace_binding_handler(
    request: Request, exc: WorkspaceBindingError
) -> JSONResponse:
    """403 with the ADR-0017 envelope."""
    from novafabric.server.errors import error_response  # noqa: PLC0415

    return error_response(403, exc.code, str(exc), exc.details)


class _AuditWindow:
    """LRU-bounded ``key → first-seen`` map: one audit entry per key per window."""

    def __init__(
        self,
        *,
        window_seconds: float = _AUDIT_WINDOW_SECONDS,
        max_keys: int = _AUDIT_MAX_KEYS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window = window_seconds
        self._max = max_keys
        self._clock = clock
        self._seen: OrderedDict[tuple[str, ...], float] = OrderedDict()
        self._lock = threading.Lock()

    def should_emit(self, key: tuple[str, ...]) -> bool:
        now = self._clock()
        with self._lock:
            first = self._seen.get(key)
            if first is not None and (now - first) <= self._window:
                self._seen.move_to_end(key)
                return False
            self._seen[key] = now
            self._seen.move_to_end(key)
            while len(self._seen) > self._max:
                self._seen.popitem(last=False)
            return True

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()


_audit_window = _AuditWindow()


def _audit_refusal(reason: str, details: dict[str, Any], subject: str) -> None:
    logger.warning(
        "API-key workspace binding refused (%s): subject=%s binding=%s requested=%s",
        reason,
        subject,
        details.get("binding"),
        details.get("requested"),
    )
    key = (subject, reason, str(details.get("requested")), str(details.get("source")))
    if not _audit_window.should_emit(key):
        return
    try:
        from novafabric.serve import audit  # noqa: PLC0415

        audit.append(
            action=AUDIT_ACTION,
            args={"reason": reason, "subject": subject, **details},
            cli_equivalent="n/a (server API-key binding enforcement, ADR-0294)",
            actor_token_fp="api_key",
            result="refused",
        )
    except Exception:  # noqa: BLE001 — auditing must never change the outcome
        logger.warning("API-key binding audit emission failed", exc_info=True)


def _workspaces_named(slug: str, db_path: Path | None) -> int:
    """How many ADR-0178 workspaces *slug* names (slugs are unique per organization).

    Raises:
        RegistryUnavailableError: the workspace store could not be read.
    """
    from novafabric.server import workspace_store  # noqa: PLC0415

    with registry_check("Workspace-binding check"):
        conn = workspace_store._get_conn(db_path=db_path)  # noqa: SLF001 — shared store helper
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM workspaces WHERE slug = ?", (slug,)
            ).fetchone()
        finally:
            conn.close()
    return int(row[0])


def enforce_key_binding(request: Request, ctx: AuthContext) -> None:
    """Refuse a bound key used outside its workspace; no-op unless enabled.

    Called from API-key verification (``server.auth``) after the key is
    resolved, so it guards every route uniformly.

    Raises:
        WorkspaceBindingError: binding unknown, a declared workspace differs, or
            the route is not open to bound keys.
    """
    config = getattr(request.app.state, "config", None)
    binding = bound_workspace(request, ctx)
    if config is None or binding is None:
        return
    db_path = Path(config.db_path) if config.db_path else None
    named = _workspaces_named(binding, db_path)
    if not named:
        _refuse_binding(ctx, binding, "which does not exist", "a workspace that exists")
    declared: list[tuple[str, str]] = []
    header = request.headers.get(WORKSPACE_HEADER)
    if header is not None:
        declared.append(("header", header.strip()))
    query = request.query_params.get("workspace")
    if query is not None:
        declared.append(("query", query.strip()))
    for source, requested in declared:
        if requested != binding:
            _refuse_mismatch(ctx, binding, requested, source)
    ws_id = request.path_params.get(WORKSPACE_PATH_PARAM)
    if ws_id is not None and not _is_bound_workspace(str(ws_id), binding, db_path):
        _refuse_mismatch(ctx, binding, str(ws_id), "path")
    rule = _route_rule(request)
    if not isinstance(rule, BindingRule):
        _refuse_org_scope(ctx, binding, rule)
    if rule is BindingRule.BY_SLUG and named > 1:
        _refuse_binding(
            ctx,
            binding,
            "a slug that names more than one workspace",
            "a workspace with a slug that no other organization uses",
        )


def enforce_bound_credential(
    request: Request, ctx: AuthContext, requested: str | None
) -> None:
    """Refuse a bound key asking for a credential not bound to its own workspace.

    For the routes that hand out a credential (API-key create and rotate,
    service-account token). *requested* is the binding the new credential would
    carry; ``None`` means unbound. No-op unless enforcement is on.

    Raises:
        WorkspaceBindingError: *requested* is not the caller's binding.
    """
    enforce_bound_target(request, ctx, requested, "credential")


def enforce_bound_target(
    request: Request, ctx: AuthContext, requested: str | None, source: str
) -> None:
    """Refuse a bound key acting on anything outside its own workspace.

    *requested* is the workspace the object has, or would get; ``None`` (no
    workspace, or all of them) is outside every binding. No-op unless
    enforcement is on.

    Raises:
        WorkspaceBindingError: *requested* is not the caller's binding.
    """
    binding = bound_workspace(request, ctx)
    if binding is not None and requested != binding:
        _refuse_mismatch(ctx, binding, requested, source)


def bound_workspace(request: Request, ctx: AuthContext) -> str | None:
    """The workspace this caller is held to, or None (unbound, or enforcement off).

    A blank name is a binding too, to a workspace that does not exist.
    """
    config = getattr(request.app.state, "config", None)
    if config is None or not config.api_keys.enforce_workspace_binding:
        return None
    return ctx.workspace


def _route_rule(request: Request) -> BindingRule | str:
    """The :data:`ROUTE_BINDING` entry of the matched route; unlisted is closed."""
    from novafabric.server.observability import resolve_route_template  # noqa: PLC0415

    key = (request.method, resolve_route_template(request.scope))
    return ROUTE_BINDING.get(key, "this route")


def _refuse_binding(ctx: AuthContext, binding: str, why: str, instead: str) -> NoReturn:
    details = {"binding": binding, "requested": None, "source": "key"}
    _audit_refusal(REASON_INVALID, details, ctx.subject)
    raise WorkspaceBindingError(
        REASON_INVALID,
        f"API key is bound to workspace {binding!r}, {why}; "
        f"create a new key for {instead}, or one without a workspace "
        "(a rotated key keeps the binding) (ADR-0294)",
        details,
    )


def _refuse_org_scope(ctx: AuthContext, binding: str, operation: str) -> NoReturn:
    details = {"binding": binding, "requested": None, "source": operation}
    _audit_refusal(REASON_ORG_SCOPE, details, ctx.subject)
    raise WorkspaceBindingError(
        REASON_ORG_SCOPE,
        f"API key is bound to workspace {binding!r}; {operation} is not limited to "
        "one workspace and needs an unbound key (ADR-0294)",
        details,
    )


def _refuse_mismatch(
    ctx: AuthContext, binding: str, requested: str | None, source: str
) -> NoReturn:
    details = {"binding": binding, "requested": requested, "source": source}
    _audit_refusal(REASON_MISMATCH, details, ctx.subject)
    target = "no workspace" if requested is None else repr(requested)
    raise WorkspaceBindingError(
        REASON_MISMATCH,
        f"API key is bound to workspace {binding!r} but the request targets "
        f"{target} ({source}) (ADR-0294)",
        details,
    )


def _is_bound_workspace(ws_id: str, binding: str, db_path: Path | None) -> bool:
    """True iff *binding* names exactly one workspace and it is *ws_id*.

    Slugs are unique only within an organization: a binding that names two
    workspaces cannot say which is meant, so neither is reachable by id.

    Raises:
        RegistryUnavailableError: the workspace store could not be read.
    """
    from novafabric.server import workspace_store  # noqa: PLC0415

    with registry_check("Workspace-binding check"):
        workspaces = workspace_store.list_workspaces(db_path=db_path)
    return [w["id"] for w in workspaces if w["slug"] == binding] == [ws_id]
