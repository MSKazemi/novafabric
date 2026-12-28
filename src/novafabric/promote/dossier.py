"""Read-only promotion dossier: what a person can check before promoting a run.

It gathers the candidate's and baseline's seal verification, their structural
diff and the maker-checker approval, using the code behind ``nova verify``,
``nova diff`` and ``nova seal verify``. Given the records, it also joins what they
say about one model version (:mod:`novafabric.promote.dossier_signals`).

It recommends nothing, approves nothing and writes nothing. There is deliberately
no overall pass/fail field: anything absent or not verified is listed in ``gaps``,
and an empty ``gaps`` is still not an approval.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric.diff import DiffEngine
from novafabric.lineage._store import LineageStore
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.dossier_records import (
    LineageEvidence,
    RecordEvidence,
    lineage_signal,
    tool_permission_signal,
    tool_schema_signal,
)
from novafabric.promote.dossier_signals import (
    EvaluationEvidence,
    EvaluationQuery,
    HumanReviewEvidence,
    ModelVersionEvidence,
    ModelVersionQuery,
    evaluation_signal,
    human_review_signal,
    model_version_signal,
)
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import PromoteTrust
from novafabric.promote.verifier import verify_sod
from novafabric.trust.novaseal.capsule_verify import verify_capsule

_MODEL_VERSION = "registry model version"
_EVALUATION = "evaluation results"
_HUMAN_REVIEW = "human review scores"
_TOOL_SCHEMAS = "tool call schemas"

#: Release signals a dossier has no answer for, so that their absence is never read as
#: "nothing wrong". The first four leave the list only when their records gave one.
#: The last two never do: lineage records only the inputs a run declared, and a permission
#: decision names no call, so neither record can show that it is complete.
NOT_ASSESSED = (
    _MODEL_VERSION,
    _EVALUATION,
    _HUMAN_REVIEW,
    _TOOL_SCHEMAS,
    "prompt and model lineage",
    "risk policy and tool behaviour rules",
)

_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
#: What the diff reads: a seal that does not cover one of these says nothing
#: about that part of the comparison.
_COMPARED_FILES = frozenset({"capsule.yaml", "env.lock", "model-calls.jsonl", "tool-calls.jsonl"})


@dataclass(frozen=True)
class CapsuleEvidence:
    path: str
    run_id: str | None
    #: ``verified``, ``failed``, ``unsealed`` or ``missing``.
    verification: str
    errors: tuple[str, ...] = ()
    #: Claims that hold only as self-asserted (``nova verify --strict`` fails on them).
    unanchored: tuple[str, ...] = ()


@dataclass(frozen=True)
class ApprovalEvidence:
    #: ``approved``, ``bypassed``, ``failed`` or ``not_checked``.
    status: str
    approver: str | None = None
    message: str = ""


@dataclass(frozen=True)
class DiffEvidence:
    #: ``compared``, ``incomplete`` or ``not_compared``.
    status: str
    #: Counts only, never prompt or response text: ``nova diff`` shows the detail.
    summary: dict[str, int] = field(default_factory=dict)
    message: str = ""


@dataclass(frozen=True)
class PromotionDossier:
    candidate: CapsuleEvidence
    baseline: CapsuleEvidence | None
    diff: DiffEvidence
    approval: ApprovalEvidence
    model_version: ModelVersionEvidence
    evaluation: EvaluationEvidence
    human_review: HumanReviewEvidence
    tool_schemas: RecordEvidence
    tool_permissions: RecordEvidence
    lineage: LineageEvidence
    #: Everything absent or unverified, one sentence each.
    gaps: tuple[str, ...]
    #: Signals with no answer here. Not a pass.
    not_assessed: tuple[str, ...] = NOT_ASSESSED

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_dossier(
    candidate: Path,
    baseline: Path | None = None,
    *,
    policy_store: PolicyStore | None = None,
    bundle_store: PromoteBundleStore | None = None,
    trust: PromoteTrust | None = None,
    ca_bundle: Path | None = None,
    tsa_ca_bundle: Path | None = None,
    model_version: ModelVersionQuery | None = None,
    evaluation: EvaluationQuery | None = None,
    data_dir: Path | None = None,
    lineage_store: LineageStore | None = None,
) -> PromotionDossier:
    """Assemble the dossier for promoting *candidate* (compared with *baseline*).

    *ca_bundle* and *tsa_ca_bundle* anchor the capsule seals; *trust* anchors the
    proposal and approval signers. Open *policy_store* with ``read_only=True``.
    *model_version* and *evaluation* name records to join. *data_dir* holds the score
    store of sealed capsules (default: the NovaFabric data directory). Open
    *lineage_store* with ``read=True``.
    """
    gaps: list[str] = []
    candidate_evidence = _capsule(candidate, "candidate", ca_bundle, tsa_ca_bundle, gaps)
    baseline_evidence = None
    if baseline is None:
        gaps.append("baseline: none was given, so nothing was compared")
        diff = DiffEvidence("not_compared", message="no baseline")
    else:
        baseline_evidence = _capsule(baseline, "baseline", ca_bundle, tsa_ca_bundle, gaps)
        verdicts = (candidate_evidence.verification, baseline_evidence.verification)
        if {"missing", "failed"} & set(verdicts):
            # A diff of an absent capsule is empty, which reads as "nothing changed".
            message = "a capsule is missing or failed verification, so nothing was compared"
            gaps.append(f"diff: {message}")
            diff = DiffEvidence("not_compared", message=message)
        else:
            diff = _diff(baseline, candidate, gaps)
            if verdicts != ("verified", "verified"):
                gaps.append("diff: it compares content that is not verified on both sides")
    approval = _approval(
        candidate, candidate_evidence.run_id, policy_store, bundle_store, trust, gaps
    )
    version_evidence = model_version_signal(candidate, model_version, gaps)

    unanchored: dict[str, set[Path]] = {}

    def held(capsule: Path) -> bool:
        # The scores of every item carry the verdict, so each capsule is held to the
        # candidate's standard. The gate reports the ones that fall short.
        item = _capsule(capsule, "item", ca_bundle, tsa_ca_bundle, [])
        for claim in item.unanchored:
            unanchored.setdefault(claim, set()).add(capsule.resolve())
        return item.verification == "verified"

    evaluation_evidence = evaluation_signal(
        candidate,
        baseline,
        evaluation,
        verified=held,
        gaps=gaps,
    )
    gaps.extend(
        f"evaluation: {len(capsules)} item capsule(s) not anchored: {claim}"
        for claim, capsules in sorted(unanchored.items())
    )
    review_evidence = human_review_signal(candidate, data_dir, gaps)
    run_id, verified = candidate_evidence.run_id, candidate_evidence.verification == "verified"
    schema_evidence = tool_schema_signal(candidate, verified, gaps)
    permission_evidence = tool_permission_signal(candidate, run_id, verified, gaps)
    lineage_evidence = lineage_signal(candidate, run_id, lineage_store, verified, gaps)
    assessed = {
        _MODEL_VERSION: version_evidence.status == "signed_claim",
        _EVALUATION: evaluation_evidence.status in ("PASS_CANDIDATE", "FAIL"),
        _HUMAN_REVIEW: review_evidence.status == "recorded",
        _TOOL_SCHEMAS: schema_evidence.status == "recorded",
    }
    return PromotionDossier(
        candidate=candidate_evidence,
        baseline=baseline_evidence,
        diff=diff,
        approval=approval,
        model_version=version_evidence,
        evaluation=evaluation_evidence,
        human_review=review_evidence,
        tool_schemas=schema_evidence,
        tool_permissions=permission_evidence,
        lineage=lineage_evidence,
        gaps=tuple(gaps),
        not_assessed=tuple(name for name in NOT_ASSESSED if not assessed.get(name, False)),
    )


def _run_id(capsule: Path) -> str | None:
    try:
        manifest = _bounded_yaml.safe_load(
            read_capsule_file(
                capsule, "capsule.yaml", operation="nova seal", max_bytes=_MAX_MANIFEST_BYTES
            )
        )
    except (OSError, ValueError, CapsuleEntryError, yaml.YAMLError, RecursionError):
        return None
    run_id = manifest.get("run_id") if isinstance(manifest, dict) else None
    return run_id if isinstance(run_id, str) and run_id else None


def _capsule(
    capsule: Path,
    role: str,
    ca_bundle: Path | None,
    tsa_ca_bundle: Path | None,
    gaps: list[str],
) -> CapsuleEvidence:
    run_id = _run_id(capsule)
    errors: tuple[str, ...] = ()
    unanchored: tuple[str, ...] = ()
    if run_id is None:
        status = "missing"
        errors = ("no readable capsule.yaml with a run_id",)
    elif not os.path.lexists(capsule / ".seal"):
        status = "unsealed"
        errors = ("the capsule has no seal",)
    else:
        try:
            result = verify_capsule(capsule, ca_bundle=ca_bundle, tsa_ca_bundle=tsa_ca_bundle)
            status = "verified" if result.valid else "failed"
            errors = tuple(result.all_errors())
            unanchored = tuple(result.strict_claims())
            uncovered = sorted(
                name
                for name in result.binding.unlisted
                if name in _COMPARED_FILES or name.startswith("outputs/")
            )
            if status == "verified" and (uncovered or not result.binding.digests_present):
                status = "failed"
                named = ", ".join(uncovered) or "the evidence files"
                errors = (f"the seal does not cover {named}",)
        except Exception as exc:  # noqa: BLE001 — unverifiable is a gap, never a pass
            status = "failed"
            errors = (f"verification did not complete ({type(exc).__name__})",)
    if status != "verified":
        gaps.append(f"{role}: {status}: {errors[0] if errors else 'verification failed'}")
    gaps.extend(f"{role}: not anchored: {claim}" for claim in unanchored)
    return CapsuleEvidence(str(capsule), run_id, status, errors, unanchored)


def _diff(baseline: Path, candidate: Path, gaps: list[str]) -> DiffEvidence:
    try:
        report = DiffEngine().compare(baseline, candidate)
    except Exception as exc:  # noqa: BLE001 — cannot compare is a gap, never "no change"
        message = f"the capsules could not be compared ({type(exc).__name__})"
        gaps.append(f"diff: {message}")
        return DiffEvidence("not_compared", message=message)
    summary = {
        "changed": report.changed_count,
        "added": report.added_count,
        "removed": report.removed_count,
        "environment_changes": len(report.env_changes),
        "output_changes": len(report.output_changes),
        "content_not_comparable": report.content_not_comparable_count,
        "skipped_malformed_lines": report.malformed_line_count,
    }
    if report.is_complete:
        return DiffEvidence("compared", summary)
    message = "the comparison is incomplete and establishes no verdict"
    gaps.append(f"diff: {message}")
    return DiffEvidence("incomplete", summary, message)


def _approval(
    candidate: Path,
    run_id: str | None,
    policy_store: PolicyStore | None,
    bundle_store: PromoteBundleStore | None,
    trust: PromoteTrust | None,
    gaps: list[str],
) -> ApprovalEvidence:
    if run_id is None or policy_store is None or bundle_store is None:
        message = "no candidate run id" if run_id is None else "no policy or bundle store given"
        gaps.append(f"approval: not checked: {message}")
        return ApprovalEvidence("not_checked", message=message)
    try:
        trust = trust or PromoteTrust.resolve()
        result = verify_sod(
            run_id, policy_store, bundle_store, trust=trust, capsule_dir=candidate
        )
    except Exception as exc:  # noqa: BLE001 — an unchecked approval is not an approval
        message = f"approval check did not complete ({type(exc).__name__})"
        gaps.append(f"approval: not checked: {message}")
        return ApprovalEvidence("not_checked", message=message)
    if not result.passed:
        gaps.append(f"approval: {result.message}")
        return ApprovalEvidence("failed", message=result.message)
    if result.bypass_used:
        gaps.append("approval: nobody approved; a bypass skipped the maker-checker checks")
        return ApprovalEvidence("bypassed", message=result.message)
    if not result.evidence_checked:
        gaps.append(f"approval: evidence files not checked: {result.evidence_not_checked}")
    if not trust.anchors:
        gaps.append("approval: the approver identity is self-asserted (no trust root)")
    return ApprovalEvidence("approved", result.approver_subject, result.message)
