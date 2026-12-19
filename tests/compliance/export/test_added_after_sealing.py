# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""A file added after sealing is not evidence: the Art. 12 and RoPA exports do not read it."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from novafabric.compliance.export import _seal_guard
from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError
from novafabric.compliance.export.euaiact_art12 import build_art12_report
from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter
from novafabric.compliance.export.models import (
    COMPLETENESS_COMPLETE,
    COMPLETENESS_MISSING,
    COMPLETENESS_PARTIAL,
    CompletenessSummaryEntry,
)
from novafabric.compliance.export.nis2 import NIS2Exporter
from novafabric.compliance.export.provenance import EvidenceSource, build_capsule_ref
from novafabric.trust.novaseal import capsule_verify

from .test_seal_invalid_is_refused import _sealed_capsule

STREAMS = ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl")
NOT_READ = "a file added after sealing is not covered by the seal and was not read"
#: Every row that reads an event-stream file.
STREAM_ROWS = (
    "automatic_event_recording",
    "traceability",
    "input_output_records",
    "risk_situation_events",
    "post_market_monitoring_events",
    "deployer_monitoring_events",
    "authority_log_access",
    "rbi_matched_input_data",
)


def _art12(capsule: Path) -> dict[str, CompletenessSummaryEntry]:
    report = build_art12_report(
        capsule, deployment_id="d1", remote_biometric_identification=True
    )
    return {entry.field_name: entry for entry in report.completeness_summary}


@pytest.mark.parametrize("field", STREAM_ROWS)
def test_art12_does_not_read_a_stream_added_after_sealing(field: str, tmp_path: Path) -> None:
    capsule = _sealed_capsule(tmp_path, late_streams=STREAMS)

    row = _art12(capsule)[field]

    assert row.evidence_source is EvidenceSource.unverifiable, row.reason
    assert row.evidence_ref is None
    assert row.status == COMPLETENESS_MISSING
    assert row.reason.endswith(NOT_READ), row.reason


def test_art12_reads_the_sealed_streams_beside_an_added_one(tmp_path: Path) -> None:
    capsule = _sealed_capsule(tmp_path, late_streams=("trace.jsonl",))

    rows = _art12(capsule)

    assert rows["traceability"].evidence_source is EvidenceSource.unverifiable
    assert rows["traceability"].reason.endswith(NOT_READ)
    for field in ("automatic_event_recording", "input_output_records"):
        assert rows[field].evidence_source is EvidenceSource.capsule_verified, field
    assert rows["tamper_evidence"].status == COMPLETENESS_MISSING
    assert "does not bind the evidence streams" in rows["tamper_evidence"].reason


def test_art12_reference_digest_leaves_added_streams_out(tmp_path: Path) -> None:
    capsule = _sealed_capsule(tmp_path, late_streams=STREAMS)

    ref = _art12(capsule)["period_of_use"].evidence_ref

    assert ref is not None
    for name in STREAMS:
        (capsule / name).unlink()
    sealed_only = build_capsule_ref(capsule, ref.verified_at)
    assert sealed_only is not None
    assert ref.content_digest == sealed_only.content_digest


def test_art12_says_nothing_about_added_files_when_none_were(tmp_path: Path) -> None:
    rows = _art12(_sealed_capsule(tmp_path))

    assert not any(NOT_READ in row.reason for row in rows.values())
    assert rows["traceability"].evidence_source is EvidenceSource.capsule_verified


def test_art12_refuses_a_capsule_that_stops_verifying_while_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _sealed_capsule(tmp_path)
    real = capsule_verify.verify_capsule
    calls: list[Path] = []

    def flipping(capsule_dir: Path, *a: Any, **kw: Any) -> Any:
        calls.append(capsule_dir)
        if len(calls) == 1:
            return real(capsule_dir, *a, **kw)
        raise RuntimeError("the capsule changed between two verifications")

    monkeypatch.setattr(capsule_verify, "verify_capsule", flipping)

    with pytest.raises(CapsuleSealInvalidError):
        _art12(capsule)


@pytest.mark.parametrize("late", [False, True])
def test_ropa_reads_a_redaction_manifest_only_if_it_is_sealed(
    late: bool, tmp_path: Path
) -> None:
    name = "redaction-manifest.json"
    capsule = _sealed_capsule(tmp_path, late_streams=(name,) if late else ())
    if late:
        (capsule / name).write_text(
            json.dumps({"entries": [{"detection_rule_id": "injected"}]}), encoding="utf-8"
        )

    entry = GDPRRoPAExporter().build_ropa_entry(capsule)

    assert entry.personal_data_categories == []
    assert entry.capsule_id == capsule.name
    assert entry.security_measures == ["dsse_envelope_signing"]


_RANK = {COMPLETENESS_MISSING: 0, COMPLETENESS_PARTIAL: 1, COMPLETENESS_COMPLETE: 2}
#: Every file name an Art. 12 row reads, plus names no row should care about.
ADDABLE = (
    *STREAMS,
    "tool-permission-events.jsonl",
    "spans.jsonl",  # named by the manifest's trace_ref
    "calls.jsonl",  # named by the manifest's model_calls_ref
    "redaction-manifest.json",
    "evidence.json",
    "notes.txt",
)


@pytest.mark.parametrize("sealed_streams", [False, True])
@pytest.mark.parametrize("added", ADDABLE)
def test_a_file_added_after_sealing_never_raises_an_art12_row(
    added: str, sealed_streams: bool, tmp_path: Path
) -> None:
    capsule = _sealed_capsule(
        tmp_path,
        late_streams=() if sealed_streams else STREAMS,
        manifest_extra={"trace_ref": "spans.jsonl", "model_calls_ref": "calls.jsonl"},
    )
    if not sealed_streams:
        for name in STREAMS:
            (capsule / name).unlink()
    if (capsule / added).exists():
        pytest.skip("sealed with this file")
    before = _art12(capsule)

    (capsule / added).write_text('{"added": "after sealing"}\n', encoding="utf-8")
    if added in ("spans.jsonl", "calls.jsonl"):
        # A file the sealed manifest names is part of the seal: no report at all.
        with pytest.raises(CapsuleSealInvalidError):
            _art12(capsule)
        return
    after = _art12(capsule)

    for field, row in after.items():
        assert _RANK[row.status] <= _RANK[before[field].status], (field, row.reason)
        if before[field].evidence_source is not EvidenceSource.capsule_verified:
            assert row.evidence_source is before[field].evidence_source, (field, row.reason)


def test_art12_with_every_stream_added_later_verifies_only_the_manifest_row(
    tmp_path: Path,
) -> None:
    rows = _art12(_sealed_capsule(tmp_path, late_streams=STREAMS))

    verified = [f for f, r in rows.items() if r.evidence_source is EvidenceSource.capsule_verified]
    assert verified == ["period_of_use"]
    complete = [f for f, r in rows.items() if r.status != COMPLETENESS_MISSING]
    assert complete == ["period_of_use"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_an_unreadable_added_file_does_not_let_the_others_be_read(tmp_path: Path) -> None:
    capsule = _sealed_capsule(tmp_path, late_streams=("trace.jsonl",))
    (capsule / "tool-permission-events.jsonl").write_text(
        json.dumps({"decision": "denied", "tool_name": "injected"}) + "\n", encoding="utf-8"
    )
    (capsule / "unreadable").write_text("x", encoding="utf-8")
    (capsule / "unreadable").chmod(0)

    rows = _art12(capsule)
    report = NIS2Exporter().build_nis2_report("inc-1", capsule, phase=2)

    assert rows["traceability"].status == COMPLETENESS_MISSING
    assert rows["traceability"].evidence_source is EvidenceSource.unverifiable
    assert report.actions_taken is None


def test_a_report_is_not_read_in_place_when_the_sealed_view_cannot_be_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _sealed_capsule(tmp_path, late_streams=("trace.jsonl",))

    def full(*args: Any, **kwargs: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(_seal_guard, "copy_capsule_tree", full)

    with pytest.raises(OSError, match="No space left"):
        _art12(capsule)
