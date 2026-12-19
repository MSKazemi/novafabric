"""A seal made before per-file digests checks ``capsule.yaml`` and no other file.

So a regulatory row read from another file is ``unverifiable`` under it, and a row read
from the manifest keeps its label.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.compliance.export.euaiact_art12 import build_art12_report
from novafabric.compliance.export.models import CompletenessSummaryEntry
from novafabric.compliance.export.nis2 import NIS2Exporter
from novafabric.compliance.export.provenance import EvidenceSource
from novafabric.trust.novaseal.capsule_verify import PRE_DIGEST_SEAL_NOTE

from .test_uncovered_evidence import (  # noqa: F401 — _isolated is an autouse fixture
    _captured,
    _isolated,
    _seal,
)

ART12_STREAM_ROWS = (
    "automatic_event_recording",
    "traceability",
    "input_output_records",
    "risk_situation_events",
    "post_market_monitoring_events",
    "deployer_monitoring_events",
    "authority_log_access",
    "rbi_matched_input_data",
)


def _sealed_with_streams(tmp_path: Path, *, with_digests: bool) -> Path:
    capsule = _captured(tmp_path)
    (capsule / "trace.jsonl").write_text('{"span": 1}\n')
    (capsule / "model-calls.jsonl").write_text('{"model": "m"}\n')
    denied = {"decision": "denied", "tool_name": "shell", "policy_id": "p1"}
    (capsule / "tool-permission-events.jsonl").write_text(json.dumps(denied) + "\n")
    _seal(capsule, tmp_path, with_digests=with_digests)
    return capsule


def _art12(capsule: Path) -> dict[str, CompletenessSummaryEntry]:
    report = build_art12_report(
        capsule, deployment_id="d1", remote_biometric_identification=True
    )
    return {entry.field_name: entry for entry in report.completeness_summary}


def _assert_row(row: CompletenessSummaryEntry, *, with_digests: bool) -> None:
    if with_digests:
        assert row.evidence_source is EvidenceSource.capsule_verified, row.reason
        assert PRE_DIGEST_SEAL_NOTE not in row.reason
    else:
        assert row.evidence_source is EvidenceSource.unverifiable, row.reason
        assert row.evidence_ref is None
        assert row.reason.startswith(PRE_DIGEST_SEAL_NOTE), row.reason
        assert "failed" not in row.reason


@pytest.mark.parametrize("with_digests", [False, True])
@pytest.mark.parametrize("field", ART12_STREAM_ROWS)
def test_an_art12_stream_row_follows_what_the_seal_covers(
    field: str, with_digests: bool, tmp_path: Path
) -> None:
    rows = _art12(_sealed_with_streams(tmp_path, with_digests=with_digests))

    _assert_row(rows[field], with_digests=with_digests)
    assert rows["period_of_use"].evidence_source is EvidenceSource.capsule_verified


@pytest.mark.parametrize("with_digests", [False, True])
def test_nis2_actions_taken_follows_what_the_seal_covers(
    with_digests: bool, tmp_path: Path
) -> None:
    capsule = _sealed_with_streams(tmp_path, with_digests=with_digests)

    report = NIS2Exporter().build_nis2_report("inc-1", capsule, phase=2)

    rows = {entry.field_name: entry for entry in report.completeness_summary}
    _assert_row(rows["actions_taken"], with_digests=with_digests)
    assert rows["first_detection_timestamp"].evidence_source is EvidenceSource.capsule_verified


@pytest.mark.parametrize("with_digests", [False, True])
def test_nis2_wording_follows_what_the_seal_covers(
    with_digests: bool, tmp_path: Path
) -> None:
    capsule = _sealed_with_streams(tmp_path, with_digests=with_digests)

    report = NIS2Exporter().build_nis2_report("inc-1", capsule, phase=2)

    reasons = {entry.field_name: entry.reason for entry in report.completeness_summary}
    plain = "Phase 2 field present"
    expected = plain if with_digests else f"{PRE_DIGEST_SEAL_NOTE}; {plain} but not verified"
    assert reasons["actions_taken"] == expected
    # capsule.yaml is what an old seal does check.
    assert reasons["first_detection_timestamp"] == "Phase 1 required field — present"
