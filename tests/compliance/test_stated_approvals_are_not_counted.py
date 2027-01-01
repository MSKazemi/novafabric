"""An approval NovaFabric did not observe is shown, and counted nowhere.

A record with ``stated_by`` is what a sender says happened (an OTLP import). It is no
evidence that a person oversaw the run.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from novafabric.compliance.export.annex_iv import AnnexIVExporter
from novafabric.compliance.export.finance.cat_collect import collect_trail_facts
from novafabric.compliance.export.finance.cat_trail import build_cat_trail
from novafabric.evidence.completeness import compute_completeness, compute_coverage

_APPROVAL = {
    "event_id": "e1",
    "run_id": "01KTB887AAAAAAAAAAAAAAAAAA",
    "capsule_id": "01KTB887AAAAAAAAAAAAAAAAAA",
    "timestamp_utc": "2026-01-01T00:00:00Z",
    "approver_id": "sre-one",
    "action": "approved",
    "target_run_id": "r",
}
_STATED = {**_APPROVAL, "event_id": "e2", "stated_by": "otlp-sender"}


def _capsule(tmp_path: Path, *records: dict[str, Any]) -> Path:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    manifest = {
        "run_id": "01KTB887AAAAAAAAAAAAAAAAAA",
        "created_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:01Z",
        "status": "success",
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    lines = "".join(json.dumps(record) + "\n" for record in records)
    (capsule / "human_approvals.jsonl").write_text(lines)
    return capsule


def _oversight(capsule: Path) -> Any:
    document = AnnexIVExporter().build_annex_iv_document("d", capsule)
    return next(e for e in document.elements if e.element_id == 11)


def test_annex_iv_names_a_stated_approval_apart(tmp_path: Path) -> None:
    element = _oversight(_capsule(tmp_path, _STATED))

    assert element.completeness_flag == "missing"
    assert "file:human_approvals.jsonl" not in element.evidence_refs
    assert "No observed record is in the capsule." in element.content
    assert "1 approval record(s) stated by the sender" in element.content


def test_annex_iv_counts_only_the_observed_one(tmp_path: Path) -> None:
    element = _oversight(_capsule(tmp_path, _APPROVAL, _STATED))

    assert "human_approvals.jsonl (1)." in element.content
    assert "1 approval record(s) stated by the sender" in element.content


def test_the_audit_trail_shows_it_and_counts_it_in_no_stage(tmp_path: Path) -> None:
    trail = build_cat_trail(collect_trail_facts(_capsule(tmp_path, _STATED)))

    (event,) = [e for e in trail.events if e.stage == "authorization"]
    assert (event.event_type, event.actor_kind, event.stated_by) == (
        "stated_human_approval",
        "stated-approver",
        "otlp-sender",
    )
    row = next(r for r in trail.rows if r.key == "authorization")
    assert (row.status, row.event_count, row.stated_event_count) == ("missing", 0, 1)


def test_an_observed_approval_is_unchanged_in_the_trail(tmp_path: Path) -> None:
    trail = build_cat_trail(collect_trail_facts(_capsule(tmp_path, _APPROVAL, _STATED)))

    row = next(r for r in trail.rows if r.key == "authorization")
    assert (row.event_count, row.stated_event_count) == (1, 1)
    assert [e.event_type for e in trail.events if e.stage == "authorization"] == [
        "human_approval",
        "stated_human_approval",
    ]


def test_completeness_counts_it_apart(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, _STATED)

    assertion = compute_completeness(capsule, "r")
    coverage = compute_coverage(capsule, "r")

    assert assertion.event_counts["human_approvals.jsonl"] == 0
    assert assertion.stated_counts == {"human_approvals.jsonl": 1}
    stream = next(s for s in coverage.streams if s.stream == "human_approvals.jsonl")
    assert (stream.observed, stream.stated, stream.state) == (0, 1, "unknown")
