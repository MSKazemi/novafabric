"""Criterion→evidence bindings (ADR-0087(b), gap-008).

A :class:`CriterionBinding` maps a compliance criterion ID (the control IDs
from the audit profiles under ``compliance/audit/profiles/``) to the specific
capsule facts that evidence it — file path + sha256 digest + optional
JSONPath (RFC 9535 dialect; path + digest alone is already a valid binding).

A verifier recomputes each digest against the bundle and re-evaluates the
binding with no NovaFabric dependency (ADR-0011 portability commitment).
"""

from __future__ import annotations

import functools
import hashlib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_serializer

from novafabric._capsule_fs import (
    CapsuleRequiredFileError,
    read_required_capsule_file,
    sha256_required_capsule_file,
)
from novafabric.compliance.audit.engine import (
    _EVIDENCE_CHECKERS,
    SEAL_UNBOUND_MESSAGE,
    evaluation_record_files,
    seal_verdict_of_evidence,
)
from novafabric.compliance.audit.loader import load_profile
from novafabric.compliance.audit.models import BLOCKING_FINDING_CODES, ControlProfile
from novafabric.compliance.export._seal_guard import add_export_note
from novafabric.evidence.intoto import dsse_sign, make_intoto_statement
from novafabric.trust.novaseal.capsule_verify import named_files, uncovered_files

BINDING_PREDICATE_TYPE = "https://novafabric.io/criterion-binding/v0"

#: evidence_type → capsule-relative file evidencing it. A file is cited only when the
#: audit engine's checker counts it — a record in it, and for ``seal_signature`` a
#: seal that verifies — so a binding never claims more than the audit does.
_OPERATION = "evidence binding"

_EVIDENCE_FILES: dict[str, str] = {
    "model_calls": "model-calls.jsonl",
    "tool_permissions": "tool-permission-events.jsonl",
    "policy_events": "tool-permission-events.jsonl",
    "seal_signature": ".seal/manifest.dsse",
    "lineage": "lineage.jsonl",
    "pii_scan": "redaction_manifest.json",
}


class EvidenceRef(BaseModel):
    """One capsule fact: path within the capsule + digest (+ optional path)."""

    path: str
    sha256: str
    jsonpath: str | None = Field(
        default=None, description="Optional RFC 9535 JSONPath into the file"
    )


class BindingFinding(BaseModel):
    """What a criterion's seal evidence cannot claim, when "absent" is not the whole story.

    ``seal_invalid`` (blocking) says the seal fails and is not cited; ``seal_unbound`` (not
    blocking) says the seal verifies and is cited but does not bind the evidence streams.
    """

    code: Literal["seal_invalid", "seal_unbound"]
    message: str
    #: A ``SEAL_REASONS`` code (additive, optional; omitted when None).
    reason: str | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_reason(self, handler: Any) -> Any:
        data = handler(self)
        if isinstance(data, dict) and data.get("reason") is None:
            data.pop("reason", None)
        return data

    @property
    def blocking(self) -> bool:
        """True for the codes that fail a gate (the audit's :data:`BLOCKING_FINDING_CODES`)."""
        return self.code in BLOCKING_FINDING_CODES


class CriterionBinding(BaseModel):
    """Machine-checkable criterion→evidence traceability (ADR-0087(b))."""

    schema_version: str = "0.1.0"
    criterion_id: str
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)
    binding_status: Literal["satisfied", "partial", "unsatisfied"]
    findings: list[BindingFinding] = Field(
        default_factory=list,
        description=(
            "Additive and optional; omitted from the serialised binding when empty. "
            "seal_invalid: the capsule carries a .seal that fails verification, which "
            "is not the same as a capsule that was never sealed. seal_unbound: the "
            ".seal verifies (and is cited) but does not name the evidence streams, so "
            "it could not show an edit to them; not blocking."
        ),
    )

    @model_serializer(mode="wrap")
    def _omit_empty_findings(self, handler: Any) -> Any:
        """A binding with no finding serialises exactly as it did before the field."""
        data = handler(self)
        if isinstance(data, dict) and not data.get("findings"):
            data.pop("findings", None)
        return data


_SEAL_INVALID = BindingFinding(
    code="seal_invalid",
    message=(
        "the capsule carries a .seal that failed seal verification (for example a member "
        "or the manifest edited after sealing, a damaged or substituted seal, or a .seal "
        "that is not a plain directory); it is not cited as evidence. A seal that verifies "
        "but does not name the evidence streams (made before evidence digests, or a stream "
        "added after sealing) cannot show edits to them and is reported separately as a "
        "non-blocking seal_unbound finding; a valid seal does not say who signed it"
    ),
)


_SEAL_UNBOUND = BindingFinding(code="seal_unbound", message=SEAL_UNBOUND_MESSAGE)


def _ref_for(capsule_dir: Path, rel_path: str) -> EvidenceRef | None:
    """The digest of a regular capsule file, or None when it is absent.

    A link, FIFO or device at *rel_path* raises ``CapsuleRequiredFileError``:
    a binding signed over a file outside the capsule, or a read that never
    returns, is not evidence (review trust-evidence-05).
    """
    digest = sha256_required_capsule_file(capsule_dir, rel_path, operation=_OPERATION)
    return None if digest is None else EvidenceRef(path=rel_path, sha256=digest)


def build_bindings(
    capsule_dir: Path,
    profile: ControlProfile | str,
    *,
    max_record_bytes: int | None = None,
) -> list[CriterionBinding]:
    """Generate bindings for every control in *profile* against one capsule.

    Status mirrors ``ControlCoverage`` semantics: all evidence present →
    ``satisfied``; some → ``partial``; none → ``unsatisfied`` (with an empty
    ref list — the absence itself is the auditable claim).

    A broken seal is reported as a ``seal_invalid`` finding, not refused: this is
    an assessment. A file the seal does not cover (added or changed after sealing)
    is never cited. Signing the result goes through the export seal gate.

    Each file is read once however many controls ask for it. With
    *max_record_bytes*, a record that is read and is over it raises
    :class:`~novafabric.compliance.audit.engine.AuditRecordTooLargeError`, as in
    :class:`~novafabric.compliance.audit.engine.AuditEngine`.
    """
    uncovered = uncovered_files(capsule_dir)
    if uncovered:
        add_export_note(
            f"run {capsule_dir.resolve().name}: not cited, not covered by the seal "
            f"{named_files(uncovered)}"
        )
    resolved = (
        load_profile(profile) if isinstance(profile, str) else profile
    )
    # The checker itself, not ``_has_evidence``: a log that cannot be read fails the
    # bind, as a lower status in a signed record would not show why.
    held = functools.cache(
        lambda evidence_type: _EVIDENCE_CHECKERS[evidence_type](capsule_dir, max_record_bytes)
    )
    ref_for = functools.cache(lambda rel_path: _ref_for(capsule_dir, rel_path))
    evaluation_files = functools.cache(
        lambda: evaluation_record_files(capsule_dir, max_record_bytes)
    )
    bindings: list[CriterionBinding] = []
    verdict = None  # verified once, and only if a control asks for a seal
    for control in resolved.controls:
        refs: list[EvidenceRef] = []
        findings: list[BindingFinding] = []
        wanted = 0
        for req in control.evidence_requirements:
            rel = _EVIDENCE_FILES.get(req.evidence_type)
            if rel is None:
                continue
            wanted += 1
            if req.evidence_type == "seal_signature":
                verdict = verdict or seal_verdict_of_evidence(capsule_dir)
                seal = verdict.coverage
                if seal in ("absent", "invalid"):
                    # A seal is evidence only when it verifies (review cli-a-03). One
                    # that exists and fails is tampering, which "absent" does not say.
                    invalid = _SEAL_INVALID.model_copy(update={"reason": verdict.reason})
                    if seal == "invalid" and invalid not in findings:
                        findings.append(invalid)
                    continue
                # a seal that verifies is cited; "unbound" only qualifies what it shows
                unbound = _SEAL_UNBOUND.model_copy(update={"reason": verdict.reason})
                if seal == "unbound" and unbound not in findings:
                    findings.append(unbound)
            if req.evidence_type == "pii_scan" and not held("pii_scan"):
                continue  # compliance-privacy-04: the PII manifest, parsed
            ref = ref_for(rel)  # first: it refuses a linked stream
            if ref is None:
                continue
            # Capture creates streams empty: a file that holds no record shows nothing.
            if req.evidence_type not in ("pii_scan", "seal_signature"):
                evidence_type = req.evidence_type
                if control.asks_about == "evaluation" and evidence_type == "model_calls":
                    evidence_type = "answered_model_calls"
                if not held(evidence_type):
                    continue
            if rel not in uncovered:
                refs.append(ref)
        if wanted and len(refs) == wanted:
            status: Literal["satisfied", "partial", "unsatisfied"] = "satisfied"
        elif refs:
            status = "partial"
        else:
            status = "unsatisfied"
        if control.asks_about is not None:
            evaluations: list[EvidenceRef] = []
            if control.asks_about == "evaluation":
                for name in evaluation_files():
                    if name not in uncovered and (ref := ref_for(name)):
                        evaluations.append(ref)
            if evaluations:
                refs += evaluations
                if status == "unsatisfied":
                    status = "partial"
            elif status == "satisfied":
                status = "partial"  # as the audit: a record does not show the outcome
        bindings.append(
            CriterionBinding(
                criterion_id=control.id,
                evidence_refs=refs,
                binding_status=status,
                findings=findings,
            )
        )
    return bindings


class BindingSubjectMissingError(FileNotFoundError):
    """The capsule has no ``capsule.yaml``, so a binding statement has no subject to sign."""


def verify_binding(capsule_dir: Path, binding: CriterionBinding) -> bool:
    """Re-check a binding: every evidence ref's digest must still match.

    A ref naming anything but a regular file inside the capsule (an absolute
    or ``..`` path, a link, a FIFO) does not match. A ``satisfied`` or
    ``partial`` binding with no evidence refs claims evidence it does not name,
    so there is nothing to re-check and it does not verify (A23); an
    ``unsatisfied`` binding with no refs claims only the absence and verifies.
    """
    if not binding.evidence_refs and binding.binding_status != "unsatisfied":
        return False
    for ref in binding.evidence_refs:
        try:
            digest = sha256_required_capsule_file(
                capsule_dir, ref.path, operation=_OPERATION
            )
        except CapsuleRequiredFileError:
            return False
        if digest is None or digest != ref.sha256:
            return False
    return True


def attest_bindings(
    capsule_dir: Path,
    run_id: str,
    bindings: list[CriterionBinding],
    signer: Any,
) -> dict[str, Any]:
    """Wrap bindings in an in-toto statement and DSSE-sign them.

    The statement's subject is the digest of the capsule's ``capsule.yaml``.

    Raises:
        BindingSubjectMissingError: the capsule has no ``capsule.yaml``. A
            signed subject digest of empty bytes would attest to a file that
            was never read (A23), so nothing is signed.
        CapsuleRequiredFileError: ``capsule.yaml`` is present but unusable (a
            link, FIFO, directory or unreadable file); never followed.
    """
    manifest = read_required_capsule_file(capsule_dir, "capsule.yaml", operation=_OPERATION)
    if manifest is None:
        raise BindingSubjectMissingError(
            f"capsule.yaml missing: nothing to bind ({capsule_dir})"
        )
    digest = hashlib.sha256(manifest).hexdigest()
    statement = make_intoto_statement(
        predicate_type=BINDING_PREDICATE_TYPE,
        subject_name=f"run-capsule/{run_id}",
        subject_sha256=digest,
        predicate={"bindings": [b.model_dump() for b in bindings]},
    )
    envelope: dict[str, Any] = dsse_sign(statement, signer)
    return envelope
