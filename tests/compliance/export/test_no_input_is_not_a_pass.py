"""A report states nothing the exporter had no input for."""

from __future__ import annotations

import json
from pathlib import Path

from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter
from novafabric.compliance.export.nist_rmf import NISTAIRMFReporter
from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import BackingState

_RUN = "01J0000000000000000000000A"
_DECLARED = {
    "controller_name": "Acme",
    "controller_contact": "dpo@example.test",
    "processing_purposes": ["support"],
    "legal_basis": "contract",
    "data_subject_categories": ["customers"],
}


def _capsule(tmp_path: Path, status: str = "production") -> Path:
    capsule = tmp_path / _RUN
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(
        f"run_id: {_RUN}\nstatus: {status}\ncapture_level: forensic\n"
    )
    return capsule


def test_ropa_does_not_complete_fields_nobody_declared(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    entry = GDPRRoPAExporter(
        {"controller_name": "Acme", "controller_contact": "dpo@example.test"}
    ).build_ropa_entry(capsule)

    assert entry.completeness == "partial"
    assert entry.missing_fields == [
        "processing_purposes",
        "legal_basis",
        "data_subject_categories",
        "personal_data_categories",
    ]
    assert entry.legal_basis == "OPERATOR_DECLARED_REQUIRED"
    assert entry.processing_purposes == ["OPERATOR_DECLARED_REQUIRED"]


def test_ropa_corrupt_pii_manifest_is_not_no_personal_data(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    for text in ("{not json", "{}", '{"entries": 5}'):
        (capsule / "redaction_manifest.json").write_text(text)
        entry = GDPRRoPAExporter(_DECLARED).build_ropa_entry(capsule)
        assert entry.missing_fields == ["personal_data_categories"], text
        assert entry.completeness == "partial", text


def test_ropa_is_complete_when_declared_and_read(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "redaction_manifest.json").write_text(
        json.dumps({"entries": [{"detection_rule_id": "EMAIL"}]})
    )
    declared = {**_DECLARED, "personal_data_categories": ["contact details"]}
    entry = GDPRRoPAExporter(declared).build_ropa_entry(capsule)
    assert entry.completeness == "complete"
    assert entry.personal_data_categories == ["contact details"]
    assert entry.detected_personal_data_categories == ["email"]
    assert entry.legal_basis == "contract"


def test_nist_risk_is_not_low_when_nothing_was_measured(
    tmp_path: Path, monkeypatch
) -> None:
    capsule = _capsule(tmp_path)
    # Stands in for a verifying seal, so the other three functions score 1.0.
    monkeypatch.setattr(
        "novafabric.compliance.export.nist_rmf.seal_is_valid_or_refuse", lambda _: True
    )
    report = NISTAIRMFReporter().build_report(capsule)
    assert report.measure_score is None
    assert report.risk_level == "medium"

    (capsule / "eval_result.json").write_text(json.dumps({"metrics": [{"value": 0.9}]}))
    # With no lifecycle stage recorded MANAGE has no score, so the best rating is medium.
    assert NISTAIRMFReporter().build_report(capsule).risk_level == "medium"
    manifest = capsule / "capsule.yaml"
    manifest.write_text(manifest.read_text() + "\ndeployment_environment: production\n")
    report = NISTAIRMFReporter().build_report(capsule)
    assert report.map_score is not None
    assert report.risk_level == "low"


def test_completeness_assertion_backs_only_its_own_run_with_events(
    tmp_path: Path,
) -> None:
    capsule = _capsule(tmp_path)
    compiler = SafetyCaseCompiler()

    def state(run_id: str, counts: dict[str, int]) -> BackingState:
        (capsule / "completeness.json").write_text(
            json.dumps({"run_id": run_id, "event_counts": counts, "generated_at": "x"})
        )
        resolved = compiler._resolve_completeness(capsule)
        assert resolved is not None
        return resolved.state

    assert state(_RUN, {"model-calls.jsonl": 1}) is BackingState.SUPPORTED
    assert state("01J0000000000000000000000B", {"model-calls.jsonl": 1}) is (
        BackingState.CONTESTED
    )
    assert state(_RUN, {}) is BackingState.UNKNOWN
    assert state(_RUN, {"model-calls.jsonl": 0}) is BackingState.UNKNOWN
