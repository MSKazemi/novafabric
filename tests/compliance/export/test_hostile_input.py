"""Exports keep working, and say what they did not read, on odd capsule and incident input."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric.compliance.export.aibom import AIBOMExporter
from novafabric.compliance.export.examiner import ISO42001Exporter
from novafabric.compliance.export.finance import cat_collect
from novafabric.compliance.export.nis2 import NIS2Exporter
from novafabric.compliance.export.prov_json import export_prov_json
from novafabric.compliance.export.public._public_incident import (
    build_public_incident_disclosure,
)
from novafabric.compliance.incident.clock import DeadlineClock
from novafabric.compliance.incident.models import Incident, IncidentSeverity


def _manifest(capsule: Path, **extra: object) -> None:
    capsule.mkdir(parents=True, exist_ok=True)
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": capsule.name, "created_at": "2026-03-01T00:00:00Z", **extra})
    )


def test_a_long_word_in_a_public_summary_is_checked_quickly() -> None:
    started = time.monotonic()
    build_public_incident_disclosure(incident_ref="inc-1", public_summary="a" * 500_000)
    assert time.monotonic() - started < 10
    with pytest.raises(ValueError, match="email address"):
        build_public_incident_disclosure(incident_ref="inc-1", public_summary="to a@b.org now")


def test_an_incident_at_the_end_of_the_calendar_still_has_deadlines() -> None:
    incident = Incident(
        title="t",
        classification="death",
        severity=IncidentSeverity("high"),
        occurred_at=datetime(9999, 12, 31, tzinfo=timezone.utc),
    )
    deadlines = DeadlineClock.compute(incident, now=datetime.now(timezone.utc))
    assert {d.deadline for d in deadlines} == {datetime.max.replace(tzinfo=timezone.utc)}


def test_one_unreadable_manifest_is_named_and_does_not_stop_the_package(tmp_path: Path) -> None:
    _manifest(tmp_path / "runs" / "good")
    (tmp_path / "runs" / "bad").mkdir()
    (tmp_path / "runs" / "bad" / "capsule.yaml").write_text("key: [\n")
    exporter = ISO42001Exporter(
        tmp_path / "runs",
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 6, 30, tzinfo=timezone.utc),
    )

    exporter.export(tmp_path / "package.zip")

    assert exporter.omitted == [
        {"capsule_id": "bad", "reason": "capsule.yaml cannot be read as YAML"}
    ]


def test_nis2_refuses_a_linked_legacy_permission_log(tmp_path: Path) -> None:
    capsule = tmp_path / "run"
    _manifest(capsule)
    (tmp_path / "outside.jsonl").write_text('{"decision": "denied"}\n')
    (capsule / "tool_permission_events.jsonl").symlink_to(tmp_path / "outside.jsonl")

    with pytest.raises(CapsuleRequiredFileError):
        NIS2Exporter().build_nis2_report("inc-1", capsule)


def test_prov_takes_an_edge_type_that_is_not_text(tmp_path: Path) -> None:
    capsule = tmp_path / "run"
    _manifest(capsule, evidence_digests={1: {}, "a": {}})
    (capsule / "lineage.jsonl").write_text(
        '{"source": "a", "target": "b", "edge_type": ["x"]}\n'
    )
    assert export_prov_json(capsule)["wasDerivedFrom"]


def test_aibom_takes_odd_tools_and_says_the_eval_result_was_not_used(tmp_path: Path) -> None:
    capsule = tmp_path / "run"
    _manifest(capsule, tools=[1, {"name": "search"}])
    (capsule / "eval_result.json").write_text("not json")

    document = AIBOMExporter().build_aibom(capsule)

    assert document.left_out["eval_result.json"] == 1
    _manifest(capsule, tools=None)
    AIBOMExporter().build_aibom(capsule)


def test_a_time_outside_utc_range_is_a_corrupt_capsule() -> None:
    with pytest.raises(cat_collect.CorruptCapsuleError, match="range of dates"):
        cat_collect._timestamp("0001-01-01T00:00:00+01:00", "created_at")
