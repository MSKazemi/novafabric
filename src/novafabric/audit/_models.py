from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class AuditEventType(str, enum.Enum):
    POLICY_ALLOW = "policy.allow"
    POLICY_DENY = "policy.deny"
    PROMOTE = "promote"
    APPROVE = "approve"
    HOLD_CREATE = "hold.create"
    HOLD_RELEASE = "hold.release"
    CAPSULE_DELETE = "capsule.delete"
    CAPSULE_REWRITE = "capsule.rewrite"  # files of a stored capsule were changed in place
    EVIDENCE_EXPORT = "evidence.export"
    ROLLBACK = "rollback"
    UNREGISTER = "unregister"
    PROMOTE_PROPOSE = "promote.propose"
    PROMOTE_APPROVE = "promote.approve"
    PROMOTE_APPROVE_REVERTED = "promote.approve_reverted"  # approval whose promotion was refused
    PROMOTE_REFUSED = "promote.refused"  # the eval or significance gate refused after the policy
    RETENTION_ACTION = "retention.action"
    ALERT_DELIVERY = "alert.delivery"  # ADR-0192: one entry per attempted alert delivery
    ROLE_ASSIGN = "role.assign"  # ADR-0246 slice 1: privileged mutations join the chained log
    ROLE_REVOKE = "role.revoke"  # ADR-0246 slice 1
    # ``nova server``: a role bound to a principal in an organization or a workspace
    MEMBERSHIP_GRANT = "membership.grant"
    MEMBERSHIP_REVOKE = "membership.revoke"
    SERVICE_ACCOUNT_CREATE = "service_account.create"  # issues a credential
    SERVICE_ACCOUNT_DISABLE = "service_account.disable"
    OFFLINE_TOKEN_REVOKE = "offline_token.revoke"
    API_KEY_CREATE = "api_key.create"  # ADR-0193
    API_KEY_REVOKE = "api_key.revoke"  # ADR-0193
    API_KEY_ROTATE = "api_key.rotate"  # ADR-0193 (slice 2)
    # ADR-0206 P2: governed metadata-index run deletion (index-only; never a capsule)
    RUN_INDEX_DELETE = "run.index_delete"  # one per run actually removed
    RUN_INDEX_DELETE_REFUSED = "run.index_delete_refused"  # one per refused request
    CAPSULE_IMPORT = "capsule.import"  # ADR-0207: one entry per `nova import` run
    TENANT_KEY_REVOKE = "tenant_key.revoke"  # ADR-0243: a tenant revoked, its KEK file deleted
    # ADR-0089: a node's signing key advanced one epoch, its previous chain key erased
    SEAL_RATCHET_ROTATE = "seal.ratchet.rotate"
    ERASURE_REQUEST = "erasure.request"  # ADR-0210: one entry per REST erasure request
    # ADR-0417: `nova pii dek-rows`, one per row of the key store repaired or removed
    DEK_ROW_REPAIR = "dek_row.repair"
    DEK_ROW_REMOVE = "dek_row.remove"
    # ADR-0181 D4: one per key that a restore's replay destroyed again, kept or failed on
    RESTORE_KEY_REPLAY = "restore.key_replay"
    # ADR-0205: webhook subscription registry lifecycle + delivery trail
    WEBHOOK_CREATE = "webhook.create"
    WEBHOOK_UPDATE = "webhook.update"
    WEBHOOK_DELETE = "webhook.delete"
    WEBHOOK_PING = "webhook.ping"
    WEBHOOK_REDELIVER = "webhook.redeliver"
    WEBHOOK_DELIVERY = "webhook.delivery"  # one entry per attempted delivery
    WEBHOOK_QUEUE_OVERFLOW = "webhook.queue.overflow"  # one per bounded window
    # ADR-0208 P2: one entry per `nova server usage reconcile` run (report or apply)
    USAGE_RECONCILE = "usage.reconcile"
    # ADR-0184 D3: one entry per server start in anonymous-admin (insecure) mode
    SERVER_INSECURE_NO_AUTH = "server.insecure_no_auth"
    # Audit H3 (2026-10-22): one entry per maker-checker bypass notification —
    # outcome delivered / failed / not_configured (promote/bypass_notify.py)
    SEAL_BYPASS_NOTIFY = "seal.bypass.notify"
    # Review r6 (2026-10-23): one entry per stored maker-checker bypass, written
    # BEFORE the bypass becomes visible; if it cannot be written the bypass is
    # refused (promote/bundle_store.py, fail closed)
    SEAL_BYPASS_CREATE = "seal.bypass.create"
    # Review r8 (2026-10-23): compensating entry for a seal.bypass.create whose
    # bypass file could not then be stored — same bypass_uuid; such a bypass never
    # counts (promote/bundle_store.py, promote/verifier.py)
    SEAL_BYPASS_ABORT = "seal.bypass.abort"


class AuditEntry(BaseModel):
    entry_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: datetime
    event_type: AuditEventType
    actor: str
    resource_id: str
    details: dict[str, Any] = Field(default_factory=dict)
    prev_hash: str | None = None
    entry_hash: str = ""
