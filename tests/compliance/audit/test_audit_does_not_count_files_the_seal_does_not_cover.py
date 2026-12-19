"""``nova audit`` does not count a file the capsule's seal does not cover as evidence."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.compliance.export.test_seal_invalid_is_refused import (
    _sealed_capsule,
    _unsealed_capsule,
)

from novafabric.compliance.audit.engine import AuditEngine
from novafabric.compliance.audit.models import (
    AuditReport,
    Control,
    ControlProfile,
    EvidenceRequirement,
)
from novafabric.trust.novaseal.capsule_verify import PRE_DIGEST_SEAL_NOTE

LINES = {
    "model_calls": ("model-calls.jsonl", '{"model": "m"}\n'),
    "tool_calls": ("tool-calls.jsonl", '{"tool": "t"}\n'),
    "lineage": ("lineage.jsonl", '{"edge": "e"}\n'),
    "tool_permissions": ("tool-permission-events.jsonl", '{"decision": "deny"}\n'),
    "policy_events": ("tool-permission-events.jsonl", '{"decision": "deny"}\n'),
}


def _scan(capsule: Path, evidence_type: str) -> AuditReport:
    profile = ControlProfile(
        id="p", name="p", framework="f", version="1",
        controls=[
            Control(
                id="c1", title="t", description="d", framework="f",
                evidence_requirements=[
                    EvidenceRequirement(evidence_type=evidence_type, description="needed")
                ],
            )
        ],
    )
    return AuditEngine(capsule.parent, profile, capsule_paths=[capsule]).scan()


@pytest.mark.parametrize("evidence_type", LINES)
def test_a_stream_added_after_sealing_is_not_evidence(evidence_type: str, tmp_path: Path) -> None:
    name, line = LINES[evidence_type]
    capsule = _sealed_capsule(tmp_path, late_streams=("model-calls.jsonl", "tool-calls.jsonl"))
    (capsule / name).write_text(line)

    report = _scan(capsule, evidence_type)

    assert report.coverages[0].status in ("missing", "not_applicable"), report.coverages[0]
    assert report.coverages[0].capsule_ids == []
    assert [f.code for f in report.findings] == ["seal_unbound"]


def test_an_edited_stream_is_not_evidence(tmp_path: Path) -> None:
    capsule = _sealed_capsule(tmp_path)
    (capsule / "model-calls.jsonl").write_text('{"model": "edited"}\n')

    report = _scan(capsule, "model_calls")

    assert report.coverages[0].status == "missing"
    assert [f.code for f in report.findings] == ["seal_invalid"]


@pytest.mark.parametrize("shape", ["covered", "unsealed"])
def test_a_covered_or_never_sealed_stream_counts(shape: str, tmp_path: Path) -> None:
    capsule = _unsealed_capsule(tmp_path) if shape == "unsealed" else _sealed_capsule(tmp_path)

    assert _scan(capsule, "model_calls").coverages[0].status == "covered"


def test_a_seal_without_file_digests_leaves_streams_unverifiable(tmp_path: Path) -> None:
    capsule = _sealed_capsule(tmp_path, bind_evidence=False)

    report = _scan(capsule, "model_calls")

    coverage = report.coverages[0]
    assert coverage.status == "missing" and coverage.capsule_ids == []
    assert coverage.evidence_missing == [f"needed — {PRE_DIGEST_SEAL_NOTE}"]
    assert [f.code for f in report.findings] == ["seal_unbound"]
    # the seal itself still verifies, and is still evidence of a seal
    assert _scan(capsule, "seal_signature").coverages[0].status == "covered"


def test_a_stream_it_never_captured_stays_missing_not_not_applicable(tmp_path: Path) -> None:
    capsule = _sealed_capsule(tmp_path, bind_evidence=False)
    name, line = LINES["tool_permissions"]
    (capsule / name).write_text(line)

    coverage = _scan(capsule, "tool_permissions").coverages[0]

    assert coverage.status == "missing", coverage
