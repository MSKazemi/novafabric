"""Response and request schemas for the ``/v0`` operations outside ADR-0227's first set.

Like :mod:`novafabric.server.schemas`, these only *describe*: a route names one in
``responses={...}`` (or ``request_body(...)``) and keeps returning, and checking, what it
did before. ``tests/server/test_openapi_matches_server.py`` calls every operation and
validates the real answer against the document made from these.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from novafabric.server.schemas import PaginationMeta
from novafabric.spec.models import AssetStatus

_TRUNCATED = "True when there are more rows than the 10,000 this route returns."

# ---------------------------------------------------------------------------
# Error bodies that are not the standard envelope
# ---------------------------------------------------------------------------


class DetailError(BaseModel):
    """An error the web framework answers, which does not use the error envelope."""

    detail: str


class StepUpDetail(BaseModel):
    code: Literal["step_up_required"]
    action: str
    max_age_seconds: int
    message: str


class StepUpError(BaseModel):
    """401 of a destructive route when the sign-in is older than the step-up limit."""

    detail: StepUpDetail


# ---------------------------------------------------------------------------
# Request bodies the routes check by hand
# ---------------------------------------------------------------------------


class CreateAssetRequest(BaseModel):
    """``POST /v0/assets`` request body."""

    spec_yaml: str = Field(min_length=1, description="The asset spec, as YAML text.")


class PromoteAssetRequest(BaseModel):
    """``PUT /v0/assets/{asset_id}/promote`` request body.

    Other fields are ignored: the promotion is recorded under the authenticated caller.
    """

    to_status: AssetStatus
    force: bool | None = Field(
        default=False,
        description=(
            "Promote although a gate refuses. A promotion to `production` still needs a "
            "policy that allows it."
        ),
    )


class ScheduleReplayRequest(BaseModel):
    """``POST /v0/replays`` request body."""

    run_id: str = Field(min_length=1, description="The capsule to replay.")
    mode: Literal["forensic", "mocked", "dry_run"]


# ---------------------------------------------------------------------------
# Administration
# ---------------------------------------------------------------------------


class FlushJwksResponse(BaseModel):
    ok: bool
    message: str


class RevokedOfflineToken(BaseModel):
    ok: bool
    token_id: str
    revoked: bool
    already_revoked: bool
    revoked_at: str


class RoleAssignment(BaseModel):
    subject: str
    role: str
    assigned_by: str
    assigned_at: str
    effective_now: bool = Field(description="False while stored assignments are not in force.")


class RoleListResponse(BaseModel):
    server_mode: bool
    roles: list[RoleAssignment]
    truncated: bool = Field(description=_TRUNCATED)
    message: str = Field(description="Why assignments are not in force; empty when they are.")


class RoleAssigned(BaseModel):
    ok: bool
    subject: str
    role: str
    assigned_by: str


class RoleRevoked(BaseModel):
    ok: bool
    subject: str
    role: str


class ApiKeyRecord(BaseModel):
    """API-key metadata. The key itself is only in the answer that created it."""

    key_id: str
    owner: str
    roles: list[str]
    workspace: str | None
    expires_at: str | None
    created_at: str
    revoked_at: str | None


class RotatedApiKeyRecord(ApiKeyRecord):
    rotate_overlap_seconds: int
    rotate_expires_at: str


class ListedApiKey(ApiKeyRecord):
    last_used_at: str | None
    rotated_to: str | None
    rotate_expires_at: str | None
    status: Literal["active", "revoked", "expired"]


class ApiKeyCreated(BaseModel):
    key: str = Field(description="The full key. Shown once, never stored.")
    api_key: ApiKeyRecord
    note: str


class ApiKeyRotated(BaseModel):
    key: str = Field(description="The successor's full key. Shown once, never stored.")
    api_key: RotatedApiKeyRecord
    overlap_seconds: int
    rotate_expires_at: str = Field(description="When the replaced key stops working.")
    note: str


class ApiKeyListResponse(BaseModel):
    api_keys: list[ListedApiKey]
    total: int = Field(description="The number of keys in this answer.")
    truncated: bool = Field(description=_TRUNCATED)


class ApiKeyRevoked(BaseModel):
    ok: bool
    key_id: str
    revoked: bool


class ServiceAccount(BaseModel):
    id: str
    name: str
    description: str
    created_by: str
    created_at: str
    disabled: int = Field(description="1 when disabled, else 0.")
    token_jti: str | None


class ServiceAccountCreated(BaseModel):
    service_account: ServiceAccount
    subject: str
    token: str = Field(description="The offline token. Shown once, never stored.")
    token_id: str
    note: str


class ServiceAccountListResponse(BaseModel):
    service_accounts: list[ServiceAccount]
    truncated: bool = Field(description=_TRUNCATED)


class ServiceAccountDisabled(BaseModel):
    ok: bool
    id: str
    disabled: bool
    token_revoked: bool


# ---------------------------------------------------------------------------
# Organizations and workspaces
# ---------------------------------------------------------------------------


class Organization(BaseModel):
    id: str
    slug: str
    name: str
    created_at: str
    created_by: str


class OrgResponse(BaseModel):
    org: Organization


class OrgListResponse(BaseModel):
    orgs: list[Organization]
    truncated: bool = Field(description=_TRUNCATED)


class DeletedById(BaseModel):
    ok: bool
    id: str


class Workspace(BaseModel):
    id: str
    org_id: str
    slug: str
    name: str
    created_at: str
    created_by: str


class Membership(BaseModel):
    principal: str
    scope_type: str
    scope_id: str
    role: str
    created_at: str
    created_by: str


class WorkspaceCreated(BaseModel):
    workspace: Workspace


class WorkspaceResponse(BaseModel):
    workspace: Workspace
    memberships: list[Membership]
    memberships_truncated: bool = Field(description=_TRUNCATED)


class WorkspaceListResponse(BaseModel):
    workspaces: list[Workspace]
    truncated: bool = Field(description=_TRUNCATED)


class MembershipGranted(BaseModel):
    ok: bool
    principal: str
    scope_type: str
    scope_id: str
    role: str
    created: bool = Field(description="False when the principal already had the role.")


class MembershipRevoked(BaseModel):
    ok: bool
    principal: str
    scope_id: str
    role: str


# ---------------------------------------------------------------------------
# Capsule deletion
# ---------------------------------------------------------------------------


class CapsuleDeleted(BaseModel):
    ok: bool
    run_id: str
    audit: dict[str, Any]
    not_erased: list[str] | None = Field(
        default=None, description="Present when a store may still hold rows of the run: its names."
    )
    residue: str | None = Field(
        default=None, description="Present when files were left on disk: the directory's name."
    )


class BulkDeleteResult(BaseModel):
    run_id: str
    outcome: Literal["deleted", "held", "not_found", "invalid_id", "duplicate", "error"]
    code: str | None = Field(default=None, description="Present on `held` and `error`.")
    message: str | None = None
    residue: str | None = None


class BulkDeleteSummary(BaseModel):
    requested: int
    deleted: int
    held: int
    not_found: int
    errors: int
    invalid_id: int
    duplicate: int
    dry_run: bool


class BulkDeleteResponse(BaseModel):
    results: list[BulkDeleteResult]
    summary: BulkDeleteSummary
    not_erased: list[str] | None = Field(
        default=None, description="Present when a store may still hold rows of a deleted run."
    )
    audit_errors: int | None = Field(
        default=None, description="Present when audit entries could not be written: how many."
    )


# ---------------------------------------------------------------------------
# Lineage, replays, suggestions
# ---------------------------------------------------------------------------


class LineageNode(BaseModel):
    node_id: str
    kind: str
    ref: str
    payload: Any


class LineageNodeListResponse(PaginationMeta):
    items: list[LineageNode]


class LineageWalkResponse(BaseModel):
    ref: str
    kind: str | None
    depth: int
    known: bool | None = Field(
        description="Whether the graph holds what was asked for: false when it does not, null "
        "for a caller limited to a workspace when the answer is empty."
    )
    nodes: list[LineageNode]
    truncated: bool = Field(description="More nodes exist past the depth or the row limit.")
    nodes_truncated: bool = Field(
        description="More nodes exist past the row limit, which a greater depth cannot help."
    )


class ReplayChainResponse(BaseModel):
    run_id: str
    known: bool | None = Field(
        description="Whether the graph holds what was asked for: false when it does not, null "
        "for a caller limited to a workspace when the answer is empty."
    )
    chain: list[LineageNode]
    truncated: bool


class ReplayJob(BaseModel):
    replay_id: str
    run_id: str
    mode: str
    status: Literal["pending", "running", "completed", "failed", "cancelled"]
    created_at: str
    finished_at: str | None
    error: str | None


class RegistrationSuggestion(BaseModel):
    asset_type: str
    detected_name: str
    detected_version: str
    confidence: float
    call_count: int
    draft_spec_yaml: str
    warnings: list[str]


class SuggestionsResponse(BaseModel):
    total_capsules_analyzed: int
    suggestions: list[RegistrationSuggestion]


# ---------------------------------------------------------------------------
# Usage and version
# ---------------------------------------------------------------------------


class WorkspaceUsage(BaseModel):
    org: str
    workspace: str
    metrics: dict[str, int]
    quota: dict[str, Any] | None = Field(
        default=None, description="Present for a workspace with a configured budget."
    )


class OrgUsage(BaseModel):
    org: str
    metrics: dict[str, int]


class UsageResponse(BaseModel):
    """``GET /v0/usage``. ``global`` and ``drift`` are answered to an admin or auditor only."""

    period: str
    workspaces: list[WorkspaceUsage]
    orgs: list[OrgUsage]
    next_cursor: str | None
    global_: dict[str, Any] | None = Field(default=None, alias="global")
    drift: dict[str, Any] | None = None


class VersionResponse(BaseModel):
    version: str
    git_sha: str
    build_sha_source: str
    schema_revision: str
    extras: list[str]
    features: dict[str, bool]


# ---------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------


class Webhook(BaseModel):
    hook_id: str
    url: str = Field(description="The target, with every part that can carry a token masked.")
    description: str
    event_types: list[str] | None
    workspace: str | None
    disabled: bool
    created_at: str
    created_by: str
    updated_at: str
    secret_at_rest: Literal["wrapped", "plaintext"]


class WebhookResponse(BaseModel):
    webhook: Webhook


class WebhookCreated(BaseModel):
    webhook: Webhook
    secret: str = Field(description="The signing secret. Shown once.")
    note: str


class WebhookListResponse(BaseModel):
    webhooks: list[Webhook]
    total: int = Field(description="The number of subscriptions in this answer.")
    truncated: bool = Field(description=_TRUNCATED)


class WebhookDeleted(BaseModel):
    ok: bool
    hook_id: str
    deleted: bool


class WebhookPinged(BaseModel):
    delivery_id: str


class WebhookDelivery(BaseModel):
    delivery_id: str
    hook_id: str
    event_id: str
    event_type: str
    payload: str
    status: Literal["pending", "retrying", "delivered", "failed", "dropped"]
    attempts: int
    last_status_code: int | None
    last_error: str | None
    next_attempt_at: str | None
    redelivery_of: str | None
    created_at: str
    updated_at: str


class WebhookDeliveryListResponse(BaseModel):
    deliveries: list[WebhookDelivery]
    next_cursor: str | None
    total: int


class WebhookRedelivered(BaseModel):
    ok: bool
    delivery_id: str
    redelivery: bool
