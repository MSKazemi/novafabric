"""Per-stream coverage: what a capsule holds, and what stays unknown."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.evidence import evidence_app
from novafabric.evidence.completeness import compute_completeness, compute_coverage


def _capsule(tmp_path: Path, manifest: str, **files: str) -> Path:
    capsule = tmp_path / "run-cov-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(manifest)
    for name, text in files.items():
        (capsule / name.replace("__", "-").replace("_jsonl", ".jsonl")).write_text(text)
    return capsule


def _states(report) -> dict:  # type: ignore[no-untyped-def]
    return {s.stream: s for s in report.streams}


def test_no_events_is_unknown_not_zero_activity(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "run_id: run-cov-1\n", model__calls_jsonl="")
    report = compute_coverage(capsule, run_id="run-cov-1")
    streams = _states(report)
    assert streams["model-calls.jsonl"].state == "unknown"  # empty file
    assert streams["tool-calls.jsonl"].state == "unknown"  # absent file
    assert streams["tool-calls.jsonl"].expected is None
    assert streams["tool-permission-events.jsonl"].state == "unsupported"
    assert report.capture_mode == "unknown"


def test_dropped_shortfall_unreadable_and_disabled_are_missing(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "run_id: run-cov-1\ntool_call_count: 3\n")
    (capsule / "tool-calls.jsonl").write_text('{"tool_call_id": "a"}\n')
    (capsule / "model-calls.jsonl").write_text('{"model": "m"}\n{broken\n')
    (capsule / "capture-health.json").write_text(
        json.dumps(
            {
                "dropped_events": {"network_events.jsonl": 2},
                "disabled_emitters": {"file_events.jsonl": "ImportError"},
            }
        )
    )
    streams = _states(compute_coverage(capsule, run_id="run-cov-1"))
    tools = streams["tool-calls.jsonl"]
    assert (tools.state, tools.observed, tools.missing, tools.expected) == ("missing", 1, 2, 3)
    models = streams["model-calls.jsonl"]
    assert (models.state, models.observed, models.missing) == ("missing", 1, 1)
    assert streams["network_events.jsonl"].missing == 2
    assert streams["file_events.jsonl"].state == "missing"


def test_otlp_import_states_its_span_denominator_and_is_never_complete(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        "run_id: run-cov-1\ncapture_mode: otel-import\nmodel_call_count: 1\n"
        "metadata:\n  capture_level: ingested-otlp\n  otlp.spans_seen: '5'\n"
        "  otlp.spans_ingested: '1'\n  otlp.spans_skipped: '4'\n",
        model__calls_jsonl='{"model": "m"}\n',
    )
    report = compute_coverage(capsule, run_id="run-cov-1")
    assert (report.capture_mode, report.capture_level) == ("otel-import", "ingested-otlp")
    assert report.import_spans is not None
    assert report.import_spans.model_dump() == {
        "seen": 5, "ingested": 1, "skipped": 4, "repeated": None,  # an older import
    }
    assert _states(report)["model-calls.jsonl"].state == "observed"
    dumped = report.model_dump_json()
    # Quoted: the field name capture_incomplete contains the word.
    assert '"complete"' not in dumped and "percent" not in dumped


def test_an_import_states_what_it_cannot_show(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "run_id: run-cov-1\ncapture_mode: otel-import\n")
    result = CliRunner().invoke(evidence_app, ["completeness", str(capsule), "--coverage"])
    assert result.exit_code == 0, result.output
    stated = " ".join(json.loads(result.output)["not_captured"])
    for subject in ("did not export", "command line", "importing machine", "files", "network"):
        assert subject in stated, subject


@pytest.mark.parametrize("manifest", ["", "capture_mode: observed\n"])
def test_other_capsules_state_no_import_limits(tmp_path: Path, manifest: str) -> None:
    capsule = _capsule(tmp_path, "run_id: run-cov-1\n" + manifest)
    assert compute_coverage(capsule, run_id="run-cov-1").not_captured == []


@pytest.mark.parametrize(
    ("files", "consequence"),
    [
        ({}, "so an empty stream does not mean that no call was made"),
        ({"model__calls_jsonl": "{}\n"}, "so others may be missing"),
        ({"tool__calls_jsonl": "{}\n"}, "so others may be missing"),
    ],
)
def test_a_truncated_capture_states_that_calls_may_be_missing(
    tmp_path: Path, files: dict[str, str], consequence: str
) -> None:
    manifest = "run_id: run-cov-1\nmetadata:\n  wire_capture: scoped-truncated\n"
    capsule = _capsule(tmp_path, manifest, **files)
    [stated] = compute_coverage(capsule, run_id="run-cov-1").not_captured
    assert stated.startswith("model and tool calls:")
    assert "metadata.wire_capture: scoped-truncated" in stated
    assert stated.endswith(consequence)


@pytest.mark.parametrize("value", ["not-reported", "unknown"])
def test_a_framework_adapter_capsule_states_its_hook_gap(tmp_path: Path, value: str) -> None:
    manifest = f"run_id: run-cov-1\ntags:\n  wire_capture: {value}\n"
    capsule = _capsule(tmp_path, manifest)
    [stated] = compute_coverage(capsule, run_id="run-cov-1").not_captured
    assert f"tags.wire_capture: {value}" in stated


def test_the_signed_assertion_has_no_new_field(tmp_path: Path) -> None:
    """The limits belong to the unsigned report; the signed predicate is unchanged."""
    capsule = _capsule(tmp_path, "run_id: run-cov-1\ncapture_mode: otel-import\n")
    assert "not_captured" not in compute_completeness(capsule, "run-cov-1").model_dump()


def test_cli_prints_the_report_and_will_not_sign_it(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "run_id: run-cov-1\n")
    result = CliRunner().invoke(evidence_app, ["completeness", str(capsule), "--coverage"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["streams"]
    refused = CliRunner().invoke(
        evidence_app, ["completeness", str(capsule), "--coverage", "--key", "k.pem"]
    )
    assert refused.exit_code == 2
