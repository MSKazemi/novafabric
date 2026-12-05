"""A broken seal says why, in a stable machine-readable code (private issue #90).

``capsule_seal_status`` answers ``invalid`` for an edited evidence file, a broken
signature and a substituted ``.seal`` alike; a refusal or audit finding could only say
"run nova verify". :func:`capsule_seal_verdict` gives the same coverage plus a
``SEAL_REASONS`` code, and every consumer carries it: the exporters' refusal
(``CapsuleSealInvalidError.reason``, the CLI and HTTP 409 text), the audit
``seal_invalid`` / ``seal_unbound`` findings, and ``POST`` KG ingest's ``seal_reason``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.compliance.audit.models import AuditFinding
from novafabric.compliance.export._seal_guard import (
    CapsuleSealInvalidError,
    seal_for_log_claims,
    seal_is_valid_or_refuse,
)
from novafabric.trust.novaseal.capsule_verify import (
    SEAL_REASONS,
    capsule_seal_coverage,
    capsule_seal_status,
    capsule_seal_verdict,
    seal_status_of,
)

from .test_seal_invalid_is_refused import _damage, _sealed_capsule, _unsealed_capsule

EXPECTED = {
    "edit-stream": "evidence_modified",
    "edit-manifest": "evidence_modified",
    "corrupt-dsse": "signature_invalid",
    "empty-dsse": "signature_invalid",
    "seal-is-a-file": "seal_not_a_directory",
    "seal-is-a-symlink": "seal_is_a_link",
    "seal-is-a-dangling-symlink": "seal_is_a_link",
}


@pytest.mark.parametrize(("how", "reason"), sorted(EXPECTED.items()))
def test_each_kind_of_damage_has_its_reason(tmp_path: Path, how: str, reason: str) -> None:
    cap = _sealed_capsule(tmp_path, "c")
    _damage(cap, how, tmp_path)
    verdict = capsule_seal_verdict(cap)
    assert verdict.coverage == "invalid"
    assert verdict.reason == reason
    assert verdict.reason in SEAL_REASONS
    # The verdict and the older entry points agree: one source of truth.
    assert capsule_seal_coverage(cap) == "invalid"
    assert capsule_seal_status(cap) == "invalid"


def test_the_detail_names_the_edited_file(tmp_path: Path) -> None:
    cap = _sealed_capsule(tmp_path, "c")
    _damage(cap, "edit-stream", tmp_path)
    assert "model-calls.jsonl" in capsule_seal_verdict(cap).detail


def test_valid_absent_and_unbound(tmp_path: Path) -> None:
    sealed = capsule_seal_verdict(_sealed_capsule(tmp_path, "ok"))
    assert (sealed.coverage, sealed.reason) == ("bound", "valid")
    assert seal_status_of(sealed) == "valid"
    absent = capsule_seal_verdict(_unsealed_capsule(tmp_path))
    assert (absent.coverage, absent.reason) == ("absent", "absent")
    assert seal_status_of(absent) == "absent"
    late = _sealed_capsule(tmp_path, "late", late_streams=("trace.jsonl",))
    unbound = capsule_seal_verdict(late, must_cover=("trace.jsonl",))
    assert (unbound.coverage, unbound.reason) == ("unbound", "unbound_files")
    assert "trace.jsonl" in unbound.detail
    assert seal_status_of(unbound) == "invalid"
    legacy = _sealed_capsule(tmp_path, "legacy", bind_evidence=False)
    old = capsule_seal_verdict(legacy, must_cover=("model-calls.jsonl",))
    assert (old.coverage, old.reason) == ("unbound", "no_evidence_digests")


def test_the_export_refusal_carries_the_reason(tmp_path: Path) -> None:
    cap = _sealed_capsule(tmp_path, "c")
    _damage(cap, "corrupt-dsse", tmp_path)
    with pytest.raises(CapsuleSealInvalidError) as info:
        seal_is_valid_or_refuse(cap)
    assert info.value.reason == "signature_invalid"
    assert "reason: signature_invalid" in str(info.value)
    assert "failed seal verification" in str(info.value)
    with pytest.raises(CapsuleSealInvalidError) as again:
        seal_for_log_claims(cap)
    assert again.value.reason == "signature_invalid"


def test_the_audit_finding_carries_the_reason(tmp_path: Path) -> None:
    from novafabric.compliance.audit.engine import _seal_findings

    cap = _sealed_capsule(tmp_path, "c")
    _damage(cap, "edit-stream", tmp_path)
    (finding,) = _seal_findings([cap])
    assert finding.code == "seal_invalid"
    assert finding.reason == "evidence_modified"
    # tool-calls.jsonl is an evidence stream the audit requires the seal to name.
    late = _sealed_capsule(tmp_path, "late", late_streams=("tool-calls.jsonl",))
    (unbound,) = _seal_findings([late])
    assert (unbound.code, unbound.reason) == ("seal_unbound", "unbound_files")


def test_the_finding_reason_is_optional_for_older_readers() -> None:
    finding = AuditFinding(code="seal_invalid", capsule_id="c", message="m")
    assert finding.reason is None


def test_the_binding_finding_carries_the_reason(tmp_path: Path) -> None:
    from novafabric.compliance.audit.loader import load_profile
    from novafabric.evidence.binding import BindingFinding, build_bindings

    profile = load_profile("iso42001")
    seal_controls = {
        c.id
        for c in profile.controls
        if any(r.evidence_type == "seal_signature" for r in c.evidence_requirements)
    }
    cap = _sealed_capsule(tmp_path, "c")
    _damage(cap, "seal-is-a-file", tmp_path)
    bindings = [b for b in build_bindings(cap, profile) if b.criterion_id in seal_controls]
    assert bindings
    for b in bindings:
        assert [(f.code, f.reason) for f in b.findings] == [("seal_invalid", "seal_not_a_directory")]
        assert b.model_dump()["findings"][0]["reason"] == "seal_not_a_directory"
    # A finding without a reason serialises exactly as before the field existed.
    assert BindingFinding(code="seal_unbound", message="m").model_dump() == {
        "code": "seal_unbound",
        "message": "m",
    }
