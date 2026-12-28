"""No view calls a run complete when a line of its record is not a JSON object.

``nova validate`` exits 0 for such a line in a stream whose readers skip it: that is
documented. The record the line held is lost all the same, so the warning says where it
is, and every report that answers "complete" says otherwise for this run.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric._capsule_incomplete import (
    CAPTURE_INCOMPLETE_REASON,
    MAX_LINE_NUMBERS,
    record_incomplete_reason,
    scan_lines,
)
from novafabric.cli.main import app
from novafabric.compliance.export.annex_iv import AnnexIVExporter
from novafabric.compliance.export.euaiact_art12 import build_art12_report
from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter
from novafabric.compliance.export.nist_rmf import CAPTURE_INCOMPLETE_MARK, NISTAIRMFReporter
from novafabric.evidence.completeness import compute_completeness
from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import BackingState, Claim

RUN_ID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
_REASON = (
    "unreadable_lines: 1 line(s) in 1 stream file(s) are not valid JSON objects, "
    "so the record of this run is not complete"
)


def _capsule(root: Path, *, broken: bool) -> Path:
    capsule = root / "capsules" / RUN_ID
    capsule.mkdir(parents=True)
    manifest = {
        "run_id": RUN_ID,
        "created_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "status": "production",
        "exit_code": 0,
        "duration_ms": 60000,
        "model_calls_ref": "model-calls.jsonl",
        "model_call_count": 1,
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    call = json.dumps({"gen_ai.request.model": "m", "started_at": "2026-01-01T00:00:01Z"})
    (capsule / "model-calls.jsonl").write_text(call + "\n", encoding="utf-8")
    tools = '{"tool_name": "a"}\n' + ('{"tool_name": "b{"x"\n' if broken else "")
    (capsule / "tool-calls.jsonl").write_text(tools + '{"tool_name": "c"}\n', encoding="utf-8")
    (capsule / "trace.jsonl").write_text('{"span": 1}\n', encoding="utf-8")
    (capsule / "eval_result.json").write_text(
        json.dumps({"metrics": [{"name": "accuracy", "value": 0.9}]}), encoding="utf-8"
    )
    return capsule


def test_the_reason_covers_whole_and_torn_lines_and_holds_no_name(tmp_path: Path) -> None:
    whole = _capsule(tmp_path / "ok", broken=False)
    assert record_incomplete_reason(whole) is None

    capsule = _capsule(tmp_path / "bad", broken=True)
    assert record_incomplete_reason(capsule) == _REASON
    (capsule / "trace.jsonl").write_bytes(b'{"span": 1}\n{"span"')
    reason = record_incomplete_reason(capsule)
    assert reason is not None
    assert "2 line(s) in 2 stream file(s)" in reason
    assert ".jsonl" not in reason

    (capsule / "capsule.yaml").unlink()
    assert record_incomplete_reason(capsule) == CAPTURE_INCOMPLETE_REASON


def test_line_numbers_are_bounded_and_the_count_is_not(tmp_path: Path) -> None:
    (tmp_path / "trace.jsonl").write_bytes(b"\n" + b"{x\n" * (MAX_LINE_NUMBERS + 3))
    count, numbers, unreadable = scan_lines(tmp_path, "trace.jsonl", torn_too=False)
    assert unreadable is None
    assert count == MAX_LINE_NUMBERS + 3
    assert numbers == list(range(2, MAX_LINE_NUMBERS + 2))
    assert scan_lines(tmp_path, "absent.jsonl", torn_too=False) == (0, [], None)


def test_validate_names_the_file_and_lines_and_says_not_complete(tmp_path: Path) -> None:
    from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: PLC0415

    capsule = CaptureOrchestrator(base_dir=tmp_path / "runs").run(command=["true"]).capsule_dir
    clean = CliRunner().invoke(app, ["validate", str(capsule)])
    assert clean.exit_code == 0, clean.output
    assert "not complete" not in clean.output

    (capsule / "trace.jsonl").write_bytes(b'{"a": 1}\n{oops\n\n{"b": 2}\nnope\n')
    result = CliRunner().invoke(app, ["validate", str(capsule)], env={"COLUMNS": "40"})
    lines = result.output.splitlines()

    assert result.exit_code == 0, result.output  # documented: these readers skip the line
    assert (
        "⚠ trace.jsonl: 2 line(s) are not valid JSON objects (first at line 2). "
        "Not read: line(s) 2, 5. The record of this run is not complete"
    ) in lines
    (valid,) = [x for x in lines if "Valid capsule" in x]
    assert valid.endswith("not complete: 2 line(s) not read")


def test_the_completeness_assertion_does_not_count_a_broken_line(tmp_path: Path) -> None:
    whole = compute_completeness(_capsule(tmp_path / "ok", broken=False), RUN_ID)
    assert whole.event_counts["tool-calls.jsonl"] == 2
    assert whole.unreadable_counts == {}

    broken = compute_completeness(_capsule(tmp_path / "bad", broken=True), RUN_ID)
    assert broken.event_counts["tool-calls.jsonl"] == 2
    assert broken.unreadable_counts == {"tool-calls.jsonl": 1}


@pytest.mark.parametrize("broken", [False, True])
def test_a_safety_case_claim_is_contested(tmp_path: Path, broken: bool) -> None:
    capsule = _capsule(tmp_path, broken=broken)
    (capsule / "criterion-bindings.json").write_text(
        json.dumps({"bindings": [{"binding_status": "satisfied"}]}), encoding="utf-8"
    )

    case = SafetyCaseCompiler(producer_version="0").build(capsule, "eu-ai-act-annex-iv-v0")
    claim = next(n for n in case.nodes if n.id == "C-annex-iv-3")

    assert isinstance(claim, Claim)
    assert claim.backing_state is (BackingState.CONTESTED if broken else BackingState.SUPPORTED)
    assert claim.contest_reason == (_REASON if broken else None)


@pytest.mark.parametrize("broken", [False, True])
def test_a_stored_assertion_that_names_unreadable_lines_is_contested(
    tmp_path: Path, broken: bool
) -> None:
    """Even when the capsule at hand reads whole: the assertion says what it saw."""
    capsule = _capsule(tmp_path, broken=False)
    stored = compute_completeness(capsule, RUN_ID).model_dump()
    stored["unreadable_counts"] = {"tool-calls.jsonl": 1} if broken else {}
    (capsule / "completeness.json").write_text(json.dumps(stored), encoding="utf-8")

    resolved = SafetyCaseCompiler(producer_version="0")
    resolved._evidence_counter = 0
    found = resolved._resolve_completeness(capsule)

    assert found is not None
    assert found.state is (BackingState.CONTESTED if broken else BackingState.SUPPORTED)


@pytest.mark.parametrize("broken", [False, True])
def test_no_compliance_report_says_complete(tmp_path: Path, broken: bool) -> None:
    capsule = _capsule(tmp_path, broken=broken)

    art12 = build_art12_report(capsule, deployment_id="d", retention_days=400)
    rows = {e.field_name: e for e in art12.completeness_summary}
    assert rows["period_of_use"].status == ("partial" if broken else "complete")
    assert (_REASON in rows["period_of_use"].reason) is broken

    annex = AnnexIVExporter().build_annex_iv_document("d", capsule)
    derived = [e for e in annex.elements if e.population_method == "capsule_derived"]
    assert any(e.completeness_flag == "complete" for e in derived) is not broken

    config = {
        "controller_name": "n",
        "controller_contact": "c",
        "processing_purposes": ["p"],
        "legal_basis": "b",
        "data_subject_categories": ["s"],
        "personal_data_categories": ["c"],
    }
    (capsule / "redaction-manifest.json").write_text('{"entries": []}', encoding="utf-8")
    ropa = GDPRRoPAExporter(config).build_ropa_entry(capsule)
    assert ropa.completeness == ("partial" if broken else "complete")
    assert ropa.missing_fields == ([_REASON] if broken else [])

    rmf = NISTAIRMFReporter().build_report(capsule)
    assert (_REASON in rmf.missing_evidence) is broken
    assert CAPTURE_INCOMPLETE_MARK not in rmf.missing_evidence
    if broken:
        assert rmf.completeness == "partial"


def test_the_server_counts_the_lines_and_says_when_it_could_not(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from novafabric.serve.app import _evidence_facts  # noqa: PLC0415

    assert _evidence_facts(_capsule(tmp_path / "ok", broken=False))["unreadable_lines"] == 0
    capsule = _capsule(tmp_path / "bad", broken=True)
    assert _evidence_facts(capsule)["unreadable_lines"] == 1
    assert _evidence_facts(capsule, (1, 1, 1, 1, 1))["unreadable_lines"] is None


def _null_line(capsule: Path) -> str:
    (capsule / "tool-calls.jsonl").write_text('{"tool_name": "a"}\nnull', encoding="utf-8")
    return "1 line(s) in 1 stream file(s) are not valid JSON objects"


def _hidden_behind_64_names(capsule: Path) -> str:
    with (capsule / "trace.jsonl").open("a", encoding="utf-8") as stream:
        stream.write("{oops\n")
    for i in range(64):
        (capsule / f"a{i:02}.jsonl").write_text("{}\n", encoding="utf-8")
    return "stream file(s) were not looked at (at most 64 are)"


@pytest.mark.parametrize("damage", [_null_line, _hidden_behind_64_names])
def test_a_line_that_is_no_object_or_was_not_looked_at_is_not_complete(
    tmp_path: Path, damage: Callable[[Path], str]
) -> None:
    from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: PLC0415

    capsule = _capsule(tmp_path, broken=False)
    said = damage(capsule)

    reason = record_incomplete_reason(capsule)
    assert reason is not None
    assert said in reason
    art12 = build_art12_report(capsule, deployment_id="d", retention_days=400)
    rows = {e.field_name: e.status for e in art12.completeness_summary}
    assert rows["period_of_use"] == "partial"
    annex = AnnexIVExporter().build_annex_iv_document("d", capsule)
    assert "complete" not in {e.completeness_flag for e in annex.elements}

    run = CaptureOrchestrator(base_dir=tmp_path / "runs").run(command=["true"]).capsule_dir
    damage(run)
    result = CliRunner().invoke(app, ["validate", str(run)], env={"COLUMNS": "40"})
    assert result.exit_code == 0, result.output
    (valid,) = [x for x in result.output.splitlines() if "Valid capsule" in x]
    assert "not complete: 1 line" in valid or "not known to be complete" in valid


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions that apply to the test user",
)
def test_annex_iv_and_article_12_refuse_the_same_unreadable_stream(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, broken=True)
    stream = capsule / "tool-calls.jsonl"
    stream.chmod(0)
    try:
        for build in (
            lambda: build_art12_report(capsule, deployment_id="d", retention_days=400),
            lambda: AnnexIVExporter().build_annex_iv_document("d", capsule),
        ):
            with pytest.raises(CapsuleRequiredFileError, match="tool-calls.jsonl"):
                build()
        reason = record_incomplete_reason(capsule)
    finally:
        stream.chmod(0o644)
    assert reason is not None
    assert "1 stream file(s) could not be read" in reason


def test_the_server_gives_no_count_when_a_stream_was_not_looked_at(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from novafabric.serve.app import _evidence_facts  # noqa: PLC0415

    capsule = _capsule(tmp_path, broken=False)
    _hidden_behind_64_names(capsule)
    assert _evidence_facts(capsule)["unreadable_lines"] is None
