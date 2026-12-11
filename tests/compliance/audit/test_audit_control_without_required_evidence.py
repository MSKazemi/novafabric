"""How the audit engine scores a control that has no required evidence.

Such a control can still be built in Python (the profile loader refuses it). With
nothing found it is ``missing``; with optional evidence found it follows the
engine's optional rule (all required met, here none, so ``covered``). A control
with no requirements at all is ``missing``.
"""

from __future__ import annotations

from pathlib import Path

from novafabric.compliance.audit.engine import AuditEngine
from novafabric.compliance.audit.models import Control, ControlProfile, EvidenceRequirement


def _profile(*requirements: EvidenceRequirement) -> ControlProfile:
    return ControlProfile(
        id="p",
        name="P",
        framework="In-house",
        version="1",
        controls=[
            Control(
                id="C-1",
                title="Control",
                description="A control.",
                framework="In-house",
                evidence_requirements=list(requirements),
            )
        ],
    )


def _optional(evidence_type: str) -> EvidenceRequirement:
    return EvidenceRequirement(
        evidence_type=evidence_type, required=False, description=f"{evidence_type} present"
    )


def _capsule(tmp_path: Path, *, model_calls: bool) -> None:
    capsule = tmp_path / "capsules" / "run-1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: run-1\n")
    if model_calls:
        (capsule / "model-calls.jsonl").write_text('{"model": "m"}\n')


def _scan(tmp_path: Path, profile: ControlProfile):  # type: ignore[no-untyped-def]
    return AuditEngine(data_dir=tmp_path, profile=profile).scan()


def test_all_optional_with_nothing_found_is_missing(tmp_path: Path) -> None:
    _capsule(tmp_path, model_calls=False)
    report = _scan(tmp_path, _profile(_optional("model_calls"), _optional("lineage")))
    cov = report.coverages[0]
    assert cov.status == "missing"
    assert cov.coverage_score == 0.0
    assert cov.evidence_found == []
    assert report.covered_controls == 0
    assert report.missing_controls == 1
    assert report.overall_score == 0.0


def test_all_optional_with_one_found_follows_the_optional_rule(tmp_path: Path) -> None:
    _capsule(tmp_path, model_calls=True)
    report = _scan(tmp_path, _profile(_optional("model_calls"), _optional("lineage")))
    cov = report.coverages[0]
    # No required requirement, so "all required met"; optional score is 1 of 2.
    assert cov.status == "covered"
    assert cov.coverage_score == 0.5
    assert cov.evidence_found == ["model_calls present"]


def test_a_control_with_no_requirements_is_missing(tmp_path: Path) -> None:
    _capsule(tmp_path, model_calls=True)
    report = _scan(tmp_path, _profile())
    cov = report.coverages[0]
    assert cov.status == "missing"
    assert cov.coverage_score == 0.0


def test_a_required_requirement_found_is_still_covered(tmp_path: Path) -> None:
    _capsule(tmp_path, model_calls=True)
    required = EvidenceRequirement(
        evidence_type="model_calls", required=True, description="model calls present"
    )
    report = _scan(tmp_path, _profile(required, _optional("lineage")))
    assert report.coverages[0].status == "covered"
