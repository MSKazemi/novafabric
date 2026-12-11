"""NIST AI RMF MP-2.1 names the tool-permission file it actually found.

MP-2.1 accepted the legacy ``tool_permission_events.jsonl`` but always reported
``data_source: tool-permission-events.jsonl``, citing a file the capsule did not have.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from novafabric.compliance.capture_coverage import (
    TOOL_PERMISSION_EVENTS_FILE,
    TOOL_PERMISSION_EVENTS_LEGACY_FILE,
)
from novafabric.compliance.export.nist_rmf import NISTAIRMFReporter, RMFMetric

_EVENT = '{"event_type":"tool_permission","tool":"web_search","allowed":true}\n'


@pytest.fixture()
def capsule_dir(tmp_path: Path) -> Path:
    d = tmp_path / "cap-mp21"
    d.mkdir()
    (d / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": "run-mp21", "capture_level": "standard"})
    )
    return d


def _mp21(capsule_dir: Path) -> RMFMetric:
    report = NISTAIRMFReporter().build_report(capsule_dir)
    return next(m for m in report.metrics if m.metric_id == "MP-2.1")


def test_legacy_file_only_is_cited_by_its_own_name(capsule_dir: Path) -> None:
    (capsule_dir / TOOL_PERMISSION_EVENTS_LEGACY_FILE).write_text(_EVENT)
    metric = _mp21(capsule_dir)
    assert metric.data_source == TOOL_PERMISSION_EVENTS_LEGACY_FILE
    assert metric.compliant is True


def test_current_file_is_cited(capsule_dir: Path) -> None:
    (capsule_dir / TOOL_PERMISSION_EVENTS_FILE).write_text(_EVENT)
    metric = _mp21(capsule_dir)
    assert metric.data_source == TOOL_PERMISSION_EVENTS_FILE
    assert metric.compliant is True


def test_both_files_cite_the_current_name(capsule_dir: Path) -> None:
    (capsule_dir / TOOL_PERMISSION_EVENTS_FILE).write_text(_EVENT)
    (capsule_dir / TOOL_PERMISSION_EVENTS_LEGACY_FILE).write_text(_EVENT)
    assert _mp21(capsule_dir).data_source == TOOL_PERMISSION_EVENTS_FILE


def test_neither_file_is_not_captured(capsule_dir: Path) -> None:
    metric = _mp21(capsule_dir)
    assert metric.compliant is None
    assert metric.value is None


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_linked_current_name_falls_back_to_real_legacy_file(
    capsule_dir: Path, tmp_path: Path
) -> None:
    # A link is never read as capsule evidence, so the real legacy file is the source.
    outside = tmp_path / "outside.jsonl"
    outside.write_text(_EVENT)
    (capsule_dir / TOOL_PERMISSION_EVENTS_FILE).symlink_to(outside)
    (capsule_dir / TOOL_PERMISSION_EVENTS_LEGACY_FILE).write_text(_EVENT)
    assert _mp21(capsule_dir).data_source == TOOL_PERMISSION_EVENTS_LEGACY_FILE
