"""One runs_cache row per run_id: the first capsule seen keeps it.

A capsule whose capsule.yaml claims another capsule's run_id used to replace
that run's row (INSERT OR REPLACE), so the dashboard listed the claimant
behind the original run's id.
"""
from __future__ import annotations

import logging
import shutil
import sqlite3
from pathlib import Path

import pytest
import yaml

from novafabric.registry import runs_cache
from novafabric.registry.runs_cache import (
    build_runs_index,
    ensure_runs_cache,
    index_runs,
    upsert_run,
)

LOGGER = "novafabric.registry.runs_cache"


@pytest.fixture(autouse=True)
def _fresh_warning_memo() -> None:
    runs_cache._WARNED_CONFLICTS.clear()


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_runs_cache(conn)
    return conn


def _capsule(base: Path, dirname: str, run_id: object, status: str = "ok") -> Path:
    d = base / dirname
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": run_id, "status": status, "created_at": "2026-12-11T10:00:00Z"})
    )
    return d


def _row(conn: sqlite3.Connection, run_id: str) -> sqlite3.Row:
    rows = conn.execute("SELECT * FROM runs_cache WHERE run_id = ?", (run_id,)).fetchall()
    assert len(rows) == 1
    return rows[0]


def test_existing_owner_keeps_the_row_on_a_full_reindex(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    owner = _capsule(tmp_path, "01RUNA", "01RUNA", status="ok")
    conn = _conn()
    assert build_runs_index(tmp_path, conn) == 1

    # Sorts before the owner, so a fresh scan would meet it first.
    _capsule(tmp_path, "00CLAIM", "01RUNA", status="error")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        result = index_runs(tmp_path, conn, incremental=False)

    assert result.conflicts == 1
    assert result.inserted == 1  # the owner, refreshed
    row = _row(conn, "01RUNA")
    assert row["capsule_path"] == str(owner.resolve())
    assert row["status"] == "ok"
    messages = [r.getMessage() for r in caplog.records]
    assert any("00CLAIM" in m and "01RUNA" in m for m in messages), messages
    # Directory names only: no absolute path in the log.
    assert not any(str(tmp_path) in m for m in messages)


def test_incremental_poll_skips_a_claimant_and_counts_it(tmp_path: Path) -> None:
    owner = _capsule(tmp_path, "01RUNA", "01RUNA")
    conn = _conn()
    build_runs_index(tmp_path, conn)
    _capsule(tmp_path, "01RUNB", "01RUNA", status="error")

    result = index_runs(tmp_path, conn, incremental=True)

    assert result == runs_cache.RunsIndexResult(inserted=0, conflicts=1)
    assert _row(conn, "01RUNA")["capsule_path"] == str(owner.resolve())


def test_within_one_scan_the_first_capsule_seen_wins(tmp_path: Path) -> None:
    first = _capsule(tmp_path, "aaa", "01SAME", status="ok")
    _capsule(tmp_path, "bbb", "01SAME", status="error")
    conn = _conn()

    result = index_runs(tmp_path, conn, incremental=False)

    assert (result.inserted, result.conflicts) == (1, 1)
    assert _row(conn, "01SAME")["capsule_path"] == str(first.resolve())


def test_a_standing_conflict_is_logged_once_across_polls(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _capsule(tmp_path, "01RUNA", "01RUNA")
    _capsule(tmp_path, "01RUNB", "01RUNA")
    conn = _conn()
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        for _ in range(3):
            index_runs(tmp_path, conn, incremental=True)
    conflict_lines = [r for r in caplog.records if "already held" in r.getMessage()]
    assert len(conflict_lines) == 1


def test_a_row_whose_capsule_is_gone_is_taken_over(tmp_path: Path) -> None:
    """Edge: a capsule moved out of band; the capsule now carrying the id gets the row."""
    old = _capsule(tmp_path, "01RUNA", "01RUNA")
    conn = _conn()
    build_runs_index(tmp_path, conn)
    shutil.rmtree(old)
    moved = _capsule(tmp_path, "moved", "01RUNA", status="error")

    result = index_runs(tmp_path, conn, incremental=False)

    assert (result.inserted, result.conflicts) == (1, 0)
    assert _row(conn, "01RUNA")["capsule_path"] == str(moved.resolve())


def test_a_row_without_a_capsule_path_is_refreshed(tmp_path: Path) -> None:
    """Edge: a row upserted with no capsule_path names no owner to protect."""
    conn = _conn()
    upsert_run(conn, {"run_id": "01RUNA", "status": "unknown", "capsule_path": None})
    cap = _capsule(tmp_path, "01RUNA", "01RUNA", status="ok")

    result = index_runs(tmp_path, conn, incremental=False)

    assert (result.inserted, result.conflicts) == (1, 0)
    assert _row(conn, "01RUNA")["capsule_path"] == str(cap.resolve())


def test_the_same_capsule_is_refreshed_not_a_conflict(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, "01RUNA", "01RUNA", status="running")
    conn = _conn()
    build_runs_index(tmp_path, conn)
    (cap / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "01RUNA", "status": "ok"}))

    result = index_runs(tmp_path, conn, incremental=False)

    assert (result.inserted, result.conflicts) == (1, 0)
    assert _row(conn, "01RUNA")["status"] == "ok"


def test_reindex_route_reports_the_conflict_count(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    token = "test-token-1234567890abcdef"
    runs = tmp_path / "runs"
    _capsule(runs, "01RUNA", "01RUNA")
    _capsule(runs, "01RUNB", "01RUNA")
    app = create_app(token=token, capsule_dir=runs, db_path=tmp_path / "r.db", static_dir=None)
    with TestClient(app) as client:
        r = client.post(
            "/api/admin/reindex-runs",
            json={"confirmed": True},
            headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"},
        )
    assert r.status_code == 200
    body = r.json()
    assert body["conflicts"] == 1
    assert body["total"] == 1
    assert str(runs) not in r.text


def test_a_fresh_index_gives_the_row_to_the_run_s_own_directory(tmp_path: Path) -> None:
    """A claimant named to sort first used to win every index built from empty."""
    _capsule(tmp_path, "00CLAIM", "01RUNA", status="error")
    owner = _capsule(tmp_path, "01RUNA", "01RUNA", status="ok")
    conn = _conn()

    result = index_runs(tmp_path, conn, incremental=False)

    assert result.conflicts == 1
    row = _row(conn, "01RUNA")
    assert row["capsule_path"] == str(owner.resolve())
    assert row["status"] == "ok"


def test_an_incremental_poll_takes_the_row_back_from_a_misnamed_holder(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The pre-parse skip must not hide the run's own capsule behind a claimant's row."""
    conn = _conn()
    claim = _capsule(tmp_path, "00CLAIM", "01RUNA", status="error")
    build_runs_index(tmp_path, conn)  # the run's own capsule is not there yet
    assert _row(conn, "01RUNA")["capsule_path"] == str(claim.resolve())

    owner = _capsule(tmp_path, "01RUNA", "01RUNA", status="ok")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        result = index_runs(tmp_path, conn, incremental=True)

    assert result.inserted == 1
    assert _row(conn, "01RUNA")["capsule_path"] == str(owner.resolve())
    assert any("00CLAIM" in r.getMessage() for r in caplog.records)
    # Steady state: the claimant stays a conflict, the owner keeps the row.
    again = index_runs(tmp_path, conn, incremental=True)
    assert (again.inserted, again.conflicts) == (0, 1)
    assert _row(conn, "01RUNA")["capsule_path"] == str(owner.resolve())


def test_a_misnamed_capsule_cannot_take_a_row_from_the_run_s_own_directory(
    tmp_path: Path,
) -> None:
    owner = _capsule(tmp_path, "01RUNA", "01RUNA", status="ok")
    conn = _conn()
    build_runs_index(tmp_path, conn)
    _capsule(tmp_path, "zzCLAIM", "01RUNA", status="error")

    for incremental in (True, False):
        result = index_runs(tmp_path, conn, incremental=incremental)
        assert result.conflicts == 1
        assert _row(conn, "01RUNA")["capsule_path"] == str(owner.resolve())


def test_an_integer_run_id_matches_its_text_row(tmp_path: Path) -> None:
    """The column is TEXT: a YAML integer id must not dodge the conflict check."""
    _capsule(tmp_path, "123", 123)
    _capsule(tmp_path, "zzz", "123")
    conn = _conn()

    result = index_runs(tmp_path, conn, incremental=False)

    assert (result.inserted, result.conflicts) == (1, 1)
    assert _row(conn, "123")["capsule_path"].endswith("123")
