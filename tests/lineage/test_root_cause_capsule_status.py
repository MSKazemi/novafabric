"""root-cause reads the outcome of captured runs from their capsules.

The graph is built by the capture writer, whose run nodes hold only the run id.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.lineage import lineage_app
from novafabric.lineage._importer import index_capsule_lineage
from novafabric.lineage._store import LineageStore
from novafabric.lineage._writer import LineageWriter
from novafabric.lineage.analytics import root_cause
from novafabric.lineage.analytics.root_cause import rank_root_causes

_FAILED: dict[str, Any] = {"status": "failure", "exit_code": 1, "error": {"type": "TimeoutError"}}


def _capture(tmp_path: Path, run_id: str, manifest: dict[str, Any]) -> Path:
    capsule = tmp_path / "caps" / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(json.dumps({"run_id": run_id, **manifest}))
    writer = LineageWriter(capsule, run_id)
    writer.write(writer.infer())
    index_capsule_lineage(capsule, db_path=tmp_path / "registry.db")
    return capsule


def _replay(of: str) -> dict[str, Any]:
    return {"status": "failure", "replay_of_run_id": of}


def _store(tmp_path: Path) -> LineageStore:
    return LineageStore(db_path=tmp_path / "registry.db")


def test_failed_upstream_run_is_responsible(tmp_path: Path) -> None:
    _capture(tmp_path, "A", _FAILED)
    _capture(tmp_path, "B", _replay("A"))
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert report.responsible is not None
    assert report.responsible.ref == "A"
    assert "error signal: TimeoutError" in report.responsible.signals
    assert report.unchecked_runs == []


def test_failed_sibling_counts_towards_correlation(tmp_path: Path) -> None:
    _capture(tmp_path, "A", _FAILED)
    _capture(tmp_path, "B", _replay("A"))
    _capture(tmp_path, "C", _replay("A"))
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert "appears in provenance of 1 other failed run(s)" in report.suspects[0].signals


def test_correlation_says_when_capsules_were_left_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(tmp_path, "A", _FAILED)
    _capture(tmp_path, "B", _replay("A"))
    monkeypatch.setattr(root_cause, "_MAX_CORRELATION_CAPSULES", 1)
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert any("Only 1 capsules were read" in note for note in report.notes)


def test_successful_upstream_run_was_checked(tmp_path: Path) -> None:
    _capture(tmp_path, "A", {"status": "success"})
    _capture(tmp_path, "B", _replay("A"))
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert report.responsible is None
    assert report.unchecked_runs == []
    assert any("No upstream node carries an error signal" in n for n in report.notes)


@pytest.mark.parametrize("manifest", [None, "{}", "status: [", "run_id: other\nstatus: failure"])
def test_unknown_outcome_is_reported_as_not_checked(
    tmp_path: Path, manifest: str | None
) -> None:
    upstream = _capture(tmp_path, "A", _FAILED)
    _capture(tmp_path, "B", _replay("A"))
    if manifest is None:
        (upstream / "capsule.yaml").unlink()
    else:
        (upstream / "capsule.yaml").write_text(manifest)
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert report.responsible is None
    assert report.unchecked_runs == ["A"]
    assert any("not checked" in n for n in report.notes)
    assert not any("No upstream node carries" in n for n in report.notes)


def test_run_id_that_is_a_path_is_not_read(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "capsule.yaml").write_text(
        json.dumps({"run_id": "../outside", "status": "failure"})
    )
    _capture(tmp_path, "B", _replay("../outside"))
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert report.responsible is None
    assert report.unchecked_runs == ["../outside"]


def test_cli_without_capsule_dir_says_not_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(tmp_path, "A", _FAILED)
    _capture(tmp_path, "B", _replay("A"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "registry.db"))
    result = CliRunner().invoke(lineage_app, ["root-cause", "B"])
    assert result.exit_code == 0, result.output
    assert "not checked" in result.output
    assert "No error signal upstream" not in result.output
