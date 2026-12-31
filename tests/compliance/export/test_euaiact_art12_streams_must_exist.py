"""The Art. 12 report reads its trace and model-call streams from the capsule.

``traceability`` and ``input_output_records`` are marked from the stream file
(``trace.jsonl``, ``model-calls.jsonl``, or the file a ``*_ref`` key names), read
as a regular file inside the capsule; a link or a directory does not count, and
neither does an empty file (capture creates the streams empty for every run). A span
NovaFabric writes about its own capture or import is no event of the system.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from novafabric.compliance.export.euaiact_art12 import build_art12_report
from novafabric.compliance.export.models import CompletenessSummaryEntry
from novafabric.compliance.export.provenance import EvidenceSource


def _row(capsule_dir: Path, key: str) -> CompletenessSummaryEntry:
    report = build_art12_report(capsule_dir, deployment_id="dep-1")
    return next(e for e in report.completeness_summary if e.field_name == key)


def _set_manifest(capsule_dir: Path, **changes: object) -> None:
    path = capsule_dir / "capsule.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest.update(changes)
    path.write_text(yaml.dump(manifest))


def test_both_streams_present_is_complete(minimal_capsule_dir: Path) -> None:
    for key in ("traceability", "input_output_records"):
        row = _row(minimal_capsule_dir, key)
        assert row.status == "complete", key
        assert row.evidence_source is EvidenceSource.capsule_verified, key


def test_empty_streams_as_capture_creates_them_are_missing(minimal_capsule_dir: Path) -> None:
    for name in ("trace.jsonl", "model-calls.jsonl", "tool-calls.jsonl"):
        (minimal_capsule_dir / name).write_text("")
    for key in (
        "automatic_event_recording",
        "traceability",
        "input_output_records",
        "risk_situation_events",
        "authority_log_access",
    ):
        row = _row(minimal_capsule_dir, key)
        assert row.status == "missing", key
        assert row.evidence_source is EvidenceSource.unverifiable, key


def test_trace_ref_without_trace_stream_is_missing(minimal_capsule_dir: Path) -> None:
    (minimal_capsule_dir / "trace.jsonl").unlink()
    row = _row(minimal_capsule_dir, "traceability")
    assert row.status == "missing"
    assert row.evidence_source is EvidenceSource.unverifiable


def test_model_calls_ref_without_stream_is_missing(minimal_capsule_dir: Path) -> None:
    (minimal_capsule_dir / "model-calls.jsonl").unlink()
    row = _row(minimal_capsule_dir, "input_output_records")
    assert row.status == "missing"
    assert row.evidence_source is EvidenceSource.unverifiable


def test_a_ref_naming_another_existing_file_counts(minimal_capsule_dir: Path) -> None:
    (minimal_capsule_dir / "trace.jsonl").unlink()
    (minimal_capsule_dir / "traces").mkdir()
    (minimal_capsule_dir / "traces" / "run.jsonl").write_text('{"span_id": "s1"}\n')
    _set_manifest(minimal_capsule_dir, trace_ref="traces/run.jsonl")
    assert _row(minimal_capsule_dir, "traceability").status == "complete"


def test_a_ref_leaving_the_capsule_does_not_count(minimal_capsule_dir: Path) -> None:
    (minimal_capsule_dir / "trace.jsonl").unlink()
    (minimal_capsule_dir.parent / "trace.jsonl").write_text("")
    _set_manifest(minimal_capsule_dir, trace_ref="../trace.jsonl")
    assert _row(minimal_capsule_dir, "traceability").status == "missing"


def test_a_non_string_ref_does_not_count(minimal_capsule_dir: Path) -> None:
    (minimal_capsule_dir / "trace.jsonl").unlink()
    _set_manifest(minimal_capsule_dir, trace_ref=["trace.jsonl"])
    assert _row(minimal_capsule_dir, "traceability").status == "missing"


def test_a_trace_stream_that_is_a_link_does_not_count(
    minimal_capsule_dir: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside-trace.jsonl"
    outside.write_text("")
    (minimal_capsule_dir / "trace.jsonl").unlink()
    (minimal_capsule_dir / "trace.jsonl").symlink_to(outside)
    assert _row(minimal_capsule_dir, "traceability").status == "missing"


def test_a_trace_stream_that_is_a_directory_does_not_count(minimal_capsule_dir: Path) -> None:
    (minimal_capsule_dir / "trace.jsonl").unlink()
    (minimal_capsule_dir / "trace.jsonl").mkdir()
    assert _row(minimal_capsule_dir, "traceability").status == "missing"


#: Every row that says something was recorded on the strength of a span.
EVENT_ROWS = (
    "automatic_event_recording",
    "traceability",
    "risk_situation_events",
    "post_market_monitoring_events",
    "deployer_monitoring_events",
    "authority_log_access",
)
NOT_COUNTED = "NovaFabric's own capture or import span is not counted"


def _write_spans(capsule_dir: Path, *names: object) -> None:
    (capsule_dir / "trace.jsonl").write_text(
        "".join(json.dumps({"span_id": f"s{i}", "name": n}) + "\n" for i, n in enumerate(names))
    )


def _empty_call_streams(capsule_dir: Path) -> None:
    for name in ("model-calls.jsonl", "tool-calls.jsonl"):
        (capsule_dir / name).write_text("")


@pytest.mark.parametrize(
    "name",
    [
        "novafabric.capture",
        "novafabric.otlp_ingest",
        "novafabric.otlp_ingest.trace",
        "novafabric.otlp_ingest.shared_span_id",
        "novafabric.temporal_import",
        "novafabric.test_report_import",
    ],
)
def test_novafabrics_own_span_alone_is_no_event(minimal_capsule_dir: Path, name: str) -> None:
    _empty_call_streams(minimal_capsule_dir)
    _write_spans(minimal_capsule_dir, name)
    for key in EVENT_ROWS:
        row = _row(minimal_capsule_dir, key)
        assert row.status == "missing", key
        assert row.evidence_source is EvidenceSource.unverifiable, key
        assert NOT_COUNTED in row.reason, key


@pytest.mark.parametrize(
    "name",
    [
        "novafabric.agent.triage",
        "novafabric.adapter.langgraph.graph",
        "smolagents.step.action",
        "search",
        ["novafabric.capture"],
    ],
    ids=["sdk-agent", "adapter", "step", "tool", "name-not-a-string"],
)
def test_a_span_of_the_system_is_an_event(minimal_capsule_dir: Path, name: object) -> None:
    _empty_call_streams(minimal_capsule_dir)
    _write_spans(minimal_capsule_dir, "novafabric.capture", name)
    assert _row(minimal_capsule_dir, "traceability").status == "complete"
    recording = _row(minimal_capsule_dir, "automatic_event_recording")
    assert recording.status == "partial"
    assert recording.evidence_source is EvidenceSource.capsule_verified


@pytest.mark.parametrize("stream", ["model-calls.jsonl", "tool-calls.jsonl"])
def test_recorded_calls_under_the_capture_span_are_a_trace(
    minimal_capsule_dir: Path, stream: str
) -> None:
    _empty_call_streams(minimal_capsule_dir)
    (minimal_capsule_dir / stream).write_text('{"parent_span_id": "s0"}\n')
    _write_spans(minimal_capsule_dir, "novafabric.capture")
    assert _row(minimal_capsule_dir, "traceability").status == "complete"
    assert _row(minimal_capsule_dir, "automatic_event_recording").status == "partial"


def test_a_real_capture_with_no_calls_records_no_event(tmp_path: Path) -> None:
    # Ties the excluded name to the one `nova capture` actually writes.
    from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: PLC0415

    capsule = CaptureOrchestrator(base_dir=tmp_path / "runs").run(command=["true"]).capsule_dir
    assert (capsule / "trace.jsonl").read_text().strip()
    for key in EVENT_ROWS:
        assert _row(capsule, key).status == "missing", key


@pytest.mark.parametrize(
    "stream",
    [
        "assets.jsonl",
        "tool-permission-events.jsonl",
        "file_events.jsonl",
        "network_events.jsonl",
        "human_approvals.jsonl",
        "state_transitions.jsonl",
        "memory_operations.jsonl",
        "guardrail_events.jsonl",
        "evaluator_events.jsonl",
        "reranker_events.jsonl",
        "vector_retrievals.jsonl",
        "a2a-tasks.jsonl",
        "agentcore-invocations.jsonl",
        "bedrock-traces.jsonl",
    ],
)
def test_a_record_in_any_event_stream_is_an_event(
    minimal_capsule_dir: Path, stream: str
) -> None:
    _empty_call_streams(minimal_capsule_dir)
    _write_spans(minimal_capsule_dir, "novafabric.otlp_ingest")
    (minimal_capsule_dir / stream).write_text('{"outcome": "blocked"}\n')
    assert _row(minimal_capsule_dir, "traceability").status == "complete"
    for key in EVENT_ROWS:
        row = _row(minimal_capsule_dir, key)
        assert row.status != "missing", key
        assert row.evidence_source is EvidenceSource.capsule_verified, key
        assert "model/tool calls" not in row.reason, key


@pytest.mark.parametrize("stream", ["energy-receipts.jsonl", "lineage.jsonl", "scores.jsonl"])
def test_measurements_and_derived_files_are_no_events(
    minimal_capsule_dir: Path, stream: str
) -> None:
    _empty_call_streams(minimal_capsule_dir)
    _write_spans(minimal_capsule_dir, "novafabric.capture")
    (minimal_capsule_dir / stream).write_text('{"a": 1}\n')
    for key in EVENT_ROWS:
        assert _row(minimal_capsule_dir, key).status == "missing", key


def test_an_otlp_import_of_one_blocked_check_records_an_event(tmp_path: Path) -> None:
    from novafabric.otel.genai_ingest import (  # noqa: PLC0415
        GenAIIngestResult,
        write_ingest_capsule,
    )

    result = GenAIIngestResult(
        guardrail_events=[
            {
                "guardrail_name": "rail",
                "guardrail_type": "input",
                "outcome": "blocked",
                "timestamp_utc": "2024-01-01T00:00:00Z",
            }
        ],
        spans_seen=1,
    )
    capsule = write_ingest_capsule(result, tmp_path)
    assert (capsule / "guardrail_events.jsonl").read_text().strip()
    assert _row(capsule, "traceability").status == "complete"
    assert _row(capsule, "automatic_event_recording").status == "partial"


def test_an_otlp_import_of_agent_spans_alone_is_partly_traceable(tmp_path: Path) -> None:
    from novafabric.otel.genai_ingest import (  # noqa: PLC0415
        GenAIIngestResult,
        write_ingest_capsule,
    )

    result = GenAIIngestResult(
        agent={"agent_name": "triage", "provider": None}, agent_span_count=2, spans_seen=2
    )
    capsule = write_ingest_capsule(result, tmp_path)
    for key in EVENT_ROWS:
        row = _row(capsule, key)
        assert row.status == "partial", key
        assert "did not keep them" in row.reason, key
