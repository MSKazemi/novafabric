"""A report never answers "met" or "complete" from a capture that stopped part way.

``nova assure`` and the eval evidence gate already flag a capsule that carries
``metadata.capture_incomplete``. What such a capture left out is unknown, so the
audit, the safety case and the compliance exports must not pass it either. Every
test builds the same capsule twice, finished and incomplete: the finished one shows
the report still passes, the incomplete one that it does not, and says why.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric._capsule_incomplete import CAPTURE_INCOMPLETE_REASON
from novafabric.cli.audit import app as audit_app
from novafabric.compliance.audit.engine import AuditEngine
from novafabric.compliance.audit.models import (
    AuditReport,
    Control,
    ControlProfile,
    EvidenceRequirement,
)
from novafabric.compliance.export._seal_guard import partial_if_capture_incomplete
from novafabric.compliance.export.annex_iv import AnnexIVExporter
from novafabric.compliance.export.euaiact_art12 import build_art12_report
from novafabric.compliance.export.finance.adverse_action import (
    build_adverse_action_pack,
)
from novafabric.compliance.export.finance.adverse_action_collect import collect_capsule_facts
from novafabric.compliance.export.finance.cat_collect import collect_trail_facts
from novafabric.compliance.export.finance.cat_trail import build_cat_trail
from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter
from novafabric.compliance.export.genai_csa_profile import build_genai_csa_profile
from novafabric.compliance.export.hipaa_safe_harbor import HIPAASafeHarborExporter
from novafabric.compliance.export.models import CompletenessSummaryEntry
from novafabric.compliance.export.nist_rmf import CAPTURE_INCOMPLETE_MARK, NISTAIRMFReporter
from novafabric.compliance.export.provenance import EvidenceSource
from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import BackingState, Claim

RUN_ID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"


def _capsule(root: Path, *, incomplete: bool, name: str = RUN_ID) -> Path:
    capsule = root / "capsules" / name
    capsule.mkdir(parents=True)
    manifest: dict[str, object] = {
        "run_id": RUN_ID,
        "created_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "status": "production",
        "exit_code": 0,
        "duration_ms": 60000,
        "model_calls_ref": "model-calls.jsonl",
        "model_call_count": 1,
    }
    if incomplete:
        manifest["metadata"] = {"capture_incomplete": "finalization had not completed"}
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    call = {"call_id": "c1", "model": "m", "timestamp": "2026-01-01T00:00:30Z"}
    (capsule / "model-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
    (capsule / "trace.jsonl").write_text('{"span": 1}\n', encoding="utf-8")
    (capsule / "eval_result.json").write_text(
        json.dumps({"metrics": [{"name": "accuracy", "value": 0.9}]}), encoding="utf-8"
    )
    return capsule


def _profile(*, required: bool = True) -> ControlProfile:
    requirement = EvidenceRequirement(
        evidence_type="model_calls", required=required, description="model calls"
    )
    control = Control(
        id="C-1",
        title="c",
        description="d",
        framework="f",
        evidence_requirements=[requirement],
    )
    return ControlProfile(id="p", name="p", framework="f", version="1", controls=[control])


@pytest.mark.parametrize("required", [True, False])
def test_audit_does_not_cover_a_control_from_an_incomplete_capsule(
    tmp_path: Path, required: bool
) -> None:
    _capsule(tmp_path / "ok", incomplete=False)
    _capsule(tmp_path / "cut", incomplete=True)

    finished = AuditEngine(tmp_path / "ok", _profile(required=required)).scan()
    engine = AuditEngine(tmp_path / "cut", _profile(required=required))
    cut = engine.scan()

    assert finished.coverages[0].status == "covered"
    assert cut.coverages[0].status == "missing"
    assert cut.coverages[0].evidence_missing == [f"model calls — {CAPTURE_INCOMPLETE_REASON}"]
    assert cut.coverages[0].evidence_integrity_not_established == []
    assert cut.coverages[0].capsule_ids == []
    assert engine.incomplete_capsule_ids == [RUN_ID]


def test_audit_still_covers_a_control_a_finished_capsule_meets(tmp_path: Path) -> None:
    _capsule(tmp_path, incomplete=False, name="finished")
    _capsule(tmp_path, incomplete=True, name="cut")

    report = AuditEngine(tmp_path, _profile()).scan()

    assert report.coverages[0].status == "covered"
    assert report.coverages[0].capsule_ids == ["finished"]


@pytest.mark.parametrize(("incomplete", "code"), [(False, 0), (True, 1)])
def test_audit_map_exit_code_and_notice(tmp_path: Path, incomplete: bool, code: int) -> None:
    _capsule(tmp_path, incomplete=incomplete)
    profile = tmp_path / "profile.yaml"
    profile.write_text(yaml.safe_dump(_profile().model_dump()), encoding="utf-8")

    result = CliRunner().invoke(
        audit_app, ["map", "--data-dir", str(tmp_path), "--profile", str(profile)],
        env={"COLUMNS": "200", "NOVAFABRIC_CAPSULE_DIR": str(tmp_path / "capsules")},
    )

    assert result.exit_code == code, result.output
    assert ("capture_incomplete" in result.output) is incomplete


def _skipped(report: AuditReport) -> list[tuple[str, list[str] | None]]:
    return [
        (f.capsule_id, f.control_ids) for f in report.findings if f.code == "capture_incomplete"
    ]


@pytest.mark.parametrize(("covered", "status"), [(True, "covered"), (False, "missing")])
def test_finding_names_each_skipped_capsule_and_control(
    tmp_path: Path, covered: bool, status: str
) -> None:
    if covered:
        _capsule(tmp_path, incomplete=False, name="finished")
    _capsule(tmp_path, incomplete=True, name="cut")

    report = AuditEngine(tmp_path, _profile()).scan()

    assert report.coverages[0].status == status
    assert _skipped(report) == [("cut", ["C-1"])]
    assert report.blocking_findings == []


def test_finding_names_a_skipped_capsule_that_holds_no_evidence(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, incomplete=True, name="cut")
    (capsule / "model-calls.jsonl").unlink()

    report = AuditEngine(tmp_path, _profile()).scan()

    assert _skipped(report) == [("cut", [])]


def test_a_record_over_the_limit_in_a_skipped_capsule_does_not_fail_the_scan(
    tmp_path: Path,
) -> None:
    _capsule(tmp_path, incomplete=False, name="a-finished")
    cut = _capsule(tmp_path, incomplete=True, name="cut")
    (cut / "model-calls.jsonl").write_text(json.dumps({"pad": "x" * 500}) + "\n", encoding="utf-8")

    report = AuditEngine(tmp_path, _profile(), max_record_bytes=200).scan()

    assert report.coverages[0].status == "covered"
    assert _skipped(report) == [("cut", ["C-1"])]


def test_no_finding_when_nothing_was_skipped(tmp_path: Path) -> None:
    _capsule(tmp_path, incomplete=False, name="finished")

    assert _skipped(AuditEngine(tmp_path, _profile()).scan()) == []


@pytest.mark.parametrize(
    "command", [["map"], ["map", "--json"], ["report", "--format", "text"]]
)
def test_cli_names_the_skipped_capsule_and_control(tmp_path: Path, command: list[str]) -> None:
    _capsule(tmp_path, incomplete=False, name="finished")
    _capsule(tmp_path, incomplete=True, name="cut")
    profile = tmp_path / "profile.yaml"
    profile.write_text(yaml.safe_dump(_profile().model_dump()), encoding="utf-8")

    result = CliRunner().invoke(
        audit_app, [*command, "--data-dir", str(tmp_path), "--profile", str(profile)],
        env={"COLUMNS": "40"},  # each finding stays on one line on any terminal
    )

    assert result.exit_code == 0, result.output
    if "--json" in command:
        (finding,) = [
            f for f in json.loads(result.output)["findings"] if f["code"] == "capture_incomplete"
        ]
        assert (finding["capsule_id"], finding["control_ids"]) == ("cut", ["C-1"])
    else:
        (line,) = [x for x in result.output.splitlines() if "capture_incomplete" in x]
        assert "cut" in line and "C-1" in line


@pytest.mark.parametrize(
    ("incomplete", "state"),
    [(False, BackingState.SUPPORTED), (True, BackingState.CONTESTED)],
)
def test_safety_case_claim(tmp_path: Path, incomplete: bool, state: BackingState) -> None:
    capsule = _capsule(tmp_path, incomplete=incomplete)
    (capsule / "criterion-bindings.json").write_text(
        json.dumps({"bindings": [{"binding_status": "satisfied"}]}), encoding="utf-8"
    )

    case = SafetyCaseCompiler(producer_version="0").build(capsule, "eu-ai-act-annex-iv-v0")
    claim = next(n for n in case.nodes if n.id == "C-annex-iv-3")

    assert isinstance(claim, Claim)
    assert claim.backing_state is state
    assert claim.contest_reason == (CAPTURE_INCOMPLETE_REASON if incomplete else None)


@pytest.mark.parametrize("incomplete", [False, True])
def test_nist_rmf_and_the_profile_over_it(tmp_path: Path, incomplete: bool) -> None:
    report = NISTAIRMFReporter().build_report(_capsule(tmp_path, incomplete=incomplete))
    areas = {m.area: m.status.value for m in build_genai_csa_profile(report, present_evidence=set()).mappings}

    assert (CAPTURE_INCOMPLETE_MARK in report.missing_evidence) is incomplete
    performance = next(m for m in report.metrics if m.metric_id == "MS-2.5")
    assert performance.compliant is (None if incomplete else True)
    assert (CAPTURE_INCOMPLETE_REASON in (performance.notes or "")) is incomplete
    assert areas["predeployment_testing"] == ("not_evidenced" if incomplete else "evidenced")
    if incomplete:
        assert report.completeness == "partial"
        assert report.risk_level != "low"


@pytest.mark.parametrize("incomplete", [False, True])
def test_art12_and_annex_iv_rows(tmp_path: Path, incomplete: bool) -> None:
    capsule = _capsule(tmp_path, incomplete=incomplete)

    art12 = build_art12_report(capsule, deployment_id="d", retention_days=400)
    rows = {e.field_name: e for e in art12.completeness_summary}
    assert rows["period_of_use"].status == ("partial" if incomplete else "complete")
    assert (CAPTURE_INCOMPLETE_REASON in rows["period_of_use"].reason) is incomplete
    assert rows["retention"].status == "complete"  # the operator's own statement

    annex = AnnexIVExporter().build_annex_iv_document("d", capsule)
    derived = [e for e in annex.elements if e.population_method == "capsule_derived"]
    assert derived
    assert any(e.completeness_flag == "complete" for e in derived) is not incomplete
    assert all(
        (CAPTURE_INCOMPLETE_REASON in (e.content or "")) is incomplete for e in derived
    )


def test_partial_rows_leave_missing_and_operator_rows_alone(tmp_path: Path) -> None:
    def row(status: str, source: EvidenceSource) -> CompletenessSummaryEntry:
        return CompletenessSummaryEntry(
            field_name="f", status=status, reason="r", evidence_source=source
        )

    rows = [
        row("complete", EvidenceSource.unverifiable),
        row("complete", EvidenceSource.operator_asserted),
        row("missing", EvidenceSource.unverifiable),
    ]

    out = partial_if_capture_incomplete(rows, _capsule(tmp_path, incomplete=True))

    assert [e.status for e in out] == ["partial", "complete", "missing"]
    assert partial_if_capture_incomplete(rows, _capsule(tmp_path / "b", incomplete=False)) == rows


@pytest.mark.parametrize("incomplete", [False, True])
def test_ropa_and_hipaa(tmp_path: Path, incomplete: bool) -> None:
    capsule = _capsule(tmp_path, incomplete=incomplete)
    (capsule / "redaction-manifest.json").write_text('{"entries": []}', encoding="utf-8")
    config = {
        "controller_name": "n",
        "controller_contact": "c",
        "processing_purposes": ["p"],
        "legal_basis": "b",
        "data_subject_categories": ["s"],
        "personal_data_categories": ["d"],
    }

    ropa = GDPRRoPAExporter(config).build_ropa_entry(capsule)
    assert ropa.completeness == ("partial" if incomplete else "complete")
    assert ropa.missing_fields == ([CAPTURE_INCOMPLETE_REASON] if incomplete else [])

    proof = HIPAASafeHarborExporter().build_proof(capsule)
    # Never "complete": detection records are all the proof reads.
    assert proof.evidence_status == "incomplete"
    assert (CAPTURE_INCOMPLETE_REASON in proof.limitations) is incomplete


@pytest.mark.parametrize("incomplete", [False, True])
def test_finance_rows(tmp_path: Path, incomplete: bool) -> None:
    capsule = _capsule(tmp_path, incomplete=incomplete)

    for rows in (
        build_adverse_action_pack(collect_capsule_facts(capsule)).rows,
        build_cat_trail(collect_trail_facts(capsule)).rows,
    ):
        present = [r for r in rows if r.status != "missing"]
        assert present
        assert all((CAPTURE_INCOMPLETE_REASON in r.reasons) is incomplete for r in present)
        if incomplete:
            assert all(r.status == "partial" for r in present)
