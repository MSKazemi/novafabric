from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel


class PolicyDeniedError(Exception):
    """Raised when a policy gate denies an operation."""

    def __init__(self, reason: str, decision_id: str = "") -> None:
        suffix = f" (decision_id={decision_id})" if decision_id else ""
        super().__init__(f"Policy denied: {reason}{suffix}")
        self.reason = reason
        self.decision_id = decision_id


class PolicySubject(BaseModel):
    user: str
    roles: list[str] = []


class PolicyResource(BaseModel):
    kind: str  # "asset" | "capsule" | "replay"
    ref: str
    asset_type: str | None = None  # "agent" | "tool" | "dataset" | "prompt" (kind == "asset")
    eval_score: float | None = None
    redaction_proof_present: bool = False
    # True when a capsule's seal does not cover its redaction proof; "present" is
    # then False, and only --allow-unsafe-skips lets the built-in gate pass it.
    redaction_proof_uncovered: bool = False
    unsafe_skips: int | None = 0  # None (Rego ``null``): could not be determined
    # True when the operator passed --allow-unsafe-skips to the export; the count
    # above stays the real one, so a policy can still refuse it.
    unsafe_skips_waived: bool = False
    dataset_ref: str | None = None
    dataset_expires_at: datetime | None = None
    lineage: dict[str, Any] = {}
    regression_report: dict[str, Any] | None = None  # serialized RegressionReport via .model_dump()
    budget: dict[str, Any] | None = None  # recorded budget rollup (ADR-0136) — see _budget.py
    # Recorded capsule deployment environment (ADR-0126 P3), verbatim — e.g.
    # "production". None (Rego ``null``) when not recorded or not capsule-scoped;
    # never inferred. See _environment.py.
    deployment_environment: str | None = None
    # Target lifecycle stage of a promotion (ADR-0312), e.g. "production". Set by the
    # `promote_direct` gate; None (Rego ``null``) for every other action.
    to_status: str | None = None
    # ``replay_attestation`` action (ADR-0094 B amendment): set only by
    # ``evidence/replay_gate.py``, which verifies the certificate signature, re-derives
    # the comparison from the capsules and verifies any approval exception. Additive and
    # optional; None (Rego ``null``) for every other action. Never fill these by hand.
    replay_attestation: dict[str, Any] | None = None
    replay_evidence: dict[str, Any] | None = None
    replay_exception: dict[str, Any] | None = None


class PolicyInput(BaseModel):
    action: str
    subject: PolicySubject
    resource: PolicyResource
    context: dict[str, Any] = {}


class PolicyDecision(BaseModel):
    allow: bool
    reason: str = ""
    decision_id: str = ""
    policy_path: str = ""
    input_snapshot: PolicyInput | None = None
    trace_text: str | None = None
