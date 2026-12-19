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


@pytest.mark.parametrize("shape", ["covered", "pre-digest", "unsealed"])
def test_a_stream_nothing_shows_was_added_still_counts(shape: str, tmp_path: Path) -> None:
    if shape == "unsealed":
        capsule = _unsealed_capsule(tmp_path)
    else:
        capsule = _sealed_capsule(tmp_path, bind_evidence=shape == "covered")

    assert _scan(capsule, "model_calls").coverages[0].status == "covered"
