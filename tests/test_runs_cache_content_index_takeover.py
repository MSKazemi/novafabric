"""When a runs_cache row changes capsule, the run's content-index rows follow it.

``maybe_index_capsule`` skips a run whose content-index state is current. When the
run's own capsule took its row back from a claimant (or a capsule replaced a row
whose capsule had vanished), the content rows still came from the previous holder
and were never refreshed, so a search for the run returned the other capsule's text.
``prune_orphaned_runs`` had the same gap: it dropped the row but kept the content rows.
"""
from __future__ import annotations

import logging
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.query import content_index
from novafabric.registry import runs_cache
from novafabric.registry.runs_cache import ensure_runs_cache, index_runs, prune_orphaned_runs


@pytest.fixture(autouse=True)
def _fresh_warning_memo() -> None:
    runs_cache._WARNED_CONFLICTS.clear()


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Record content-index calls as (op, run_id, capsule dir name)."""
    seen: list[tuple[str, str, str]] = []

    def _delete(conn: Any, run_id: str) -> None:
        seen.append(("delete", run_id, ""))

    def _index(conn: Any, capsule_dir: Path, run_id: str) -> None:
        seen.append(("index", run_id, capsule_dir.name))

    monkeypatch.setattr(content_index, "delete_run", _delete)
    monkeypatch.setattr(content_index, "maybe_index_capsule", _index)
    return seen


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    ensure_runs_cache(conn)
    return conn


def _capsule(base: Path, dirname: str, run_id: str) -> Path:
    d = base / dirname
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": run_id, "status": "ok", "created_at": "2026-12-11T10:00:00Z"})
    )
    return d


def test_the_runs_own_capsule_taking_the_row_back_clears_the_old_content(
    tmp_path: Path, calls: list[tuple[str, str, str]]
) -> None:
    _capsule(tmp_path, "aaa-claimant", "01RUNX")
    conn = _conn()
    index_runs(tmp_path, conn)
    assert calls == [("index", "01RUNX", "aaa-claimant")]
    calls.clear()

    _capsule(tmp_path, "01RUNX", "01RUNX")
    index_runs(tmp_path, conn)

    # Cleared first, then indexed from the run's own capsule.
    assert calls == [("delete", "01RUNX", ""), ("index", "01RUNX", "01RUNX")]


def test_replacing_a_row_whose_capsule_vanished_clears_the_old_content(
    tmp_path: Path, calls: list[tuple[str, str, str]]
) -> None:
    old = _capsule(tmp_path / "old", "01RUNY", "01RUNY")
    conn = _conn()
    index_runs(tmp_path / "old", conn)
    shutil.rmtree(old)
    calls.clear()

    _capsule(tmp_path / "new", "01RUNY", "01RUNY")
    index_runs(tmp_path / "new", conn, incremental=False)

    assert calls == [("delete", "01RUNY", ""), ("index", "01RUNY", "01RUNY")]


def test_reindexing_the_same_capsule_does_not_clear_its_content(
    tmp_path: Path, calls: list[tuple[str, str, str]]
) -> None:
    _capsule(tmp_path, "01RUNZ", "01RUNZ")
    conn = _conn()
    index_runs(tmp_path, conn)
    index_runs(tmp_path, conn, incremental=False)
    assert ("delete", "01RUNZ", "") not in calls


def test_a_skipped_claimant_neither_clears_nor_indexes(
    tmp_path: Path, calls: list[tuple[str, str, str]]
) -> None:
    _capsule(tmp_path, "01RUNW", "01RUNW")
    _capsule(tmp_path, "zzz-claimant", "01RUNW")
    index_runs(tmp_path, _conn())
    assert calls == [("index", "01RUNW", "01RUNW")]


def test_a_failing_clear_does_not_stop_the_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    indexed: list[str] = []

    def _boom(conn: Any, run_id: str) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(content_index, "delete_run", _boom)
    monkeypatch.setattr(
        content_index, "maybe_index_capsule", lambda conn, d, run_id: indexed.append(d.name)
    )
    _capsule(tmp_path, "aaa-claimant", "01RUNV")
    conn = _conn()
    index_runs(tmp_path, conn)
    _capsule(tmp_path, "01RUNV", "01RUNV")

    with caplog.at_level(logging.WARNING, logger="novafabric.registry.runs_cache"):
        result = index_runs(tmp_path, conn)

    assert result.inserted == 1
    assert indexed == ["aaa-claimant", "01RUNV"]
    assert "could not clear content index rows of run 01RUNV" in caplog.text


def test_pruning_an_orphan_clears_its_content(
    tmp_path: Path, calls: list[tuple[str, str, str]]
) -> None:
    gone = _capsule(tmp_path, "01RUNU", "01RUNU")
    _capsule(tmp_path, "01RUNT", "01RUNT")
    conn = _conn()
    index_runs(tmp_path, conn)
    shutil.rmtree(gone)
    calls.clear()

    assert prune_orphaned_runs(conn) == 1
    assert calls == [("delete", "01RUNU", "")]


def test_pruning_nothing_clears_nothing(
    tmp_path: Path, calls: list[tuple[str, str, str]]
) -> None:
    _capsule(tmp_path, "01RUNS", "01RUNS")
    conn = _conn()
    index_runs(tmp_path, conn)
    calls.clear()
    assert prune_orphaned_runs(conn) == 0
    assert calls == []
