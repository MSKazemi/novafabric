"""The Art. 12 report reads its trace and model-call streams from the capsule.

``traceability`` and ``input_output_records`` are marked from the stream file
(``trace.jsonl``, ``model-calls.jsonl``, or the file a ``*_ref`` key names), read
as a regular file inside the capsule; a link or a directory does not count, and
neither does an empty file (capture creates the streams empty for every run).
"""

from __future__ import annotations

from pathlib import Path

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
