"""What a full pass over an index that is already right writes, and that it repairs one that is not.

``nova serve`` runs a full pass at every start. It used to replace every row, so the
registry was write-locked from the first capsule to the last although nothing changed.
"""
from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.registry import _index_stamp, runs_cache, store
from novafabric.registry.runs_cache import index_runs
from novafabric.serve import capsule_loader

RUNS = 12


def _manifest(i: int) -> dict[str, Any]:
    return {
        "run_id": f"run-{i:02d}",
        "status": "success" if i % 3 else "failure",
        "created_at": None if i == 5 else f"2026-07-{1 + i:02d}T08:00:00Z",
        "finished_at": f"2026-07-{1 + i:02d}T08:00:05Z",
        "duration_ms": 5000 + i,  # an integer, held in a REAL column
        "exit_code": 0 if i % 3 else 1,
        "model_call_count": i,
        "command": ["python", f"agent-{i}.py"] if i % 4 else [],
        "novafabric_version": "0.122.0",
    }


def _write(capsules: Path, i: int, **changes: Any) -> Path:
    capsule = capsules / f"run-{i:02d}"
    capsule.mkdir(parents=True, exist_ok=True)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({**_manifest(i), **changes}))
    return capsule


def _rows(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in conn.execute("SELECT * FROM runs_cache ORDER BY run_id")]


def _log_writes(conn: sqlite3.Connection) -> None:
    """Note ``(table, run_id)`` of every row written from here on."""
    conn.execute("CREATE TEMP TABLE written (tbl TEXT, run_id TEXT)")
    for table in ("runs_cache", "capsule_index_state", "capsule_docs"):
        for event, row in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
            conn.execute(
                f"CREATE TEMP TRIGGER log_{table}_{event} AFTER {event} ON {table} "
                f"BEGIN INSERT INTO written VALUES ('{table}', {row}.run_id); END"
            )


@pytest.fixture()
def capsules(tmp_path: Path) -> Path:
    for i in range(RUNS):
        _write(tmp_path / "capsules", i)
    return tmp_path / "capsules"


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.fixture()
def conn(capsules: Path, db: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A registry whose index holds every capsule."""
    # No row gets a stamp: writing one is tests/test_runs_index_manifest_stamp.py's subject.
    monkeypatch.setattr(_index_stamp, "SETTLE_NS", 3_600_000_000_000)
    conn = store.get_connection(db)
    store.init_schema(conn)
    runs_cache.ensure_runs_cache(conn)
    assert index_runs(capsules, conn, incremental=False).inserted == RUNS
    yield conn
    conn.close()


def test_a_second_full_pass_writes_nothing(conn: sqlite3.Connection, capsules: Path) -> None:
    before, changes = _rows(conn), conn.total_changes
    result = index_runs(capsules, conn, incremental=False)
    assert conn.total_changes == changes
    assert _rows(conn) == before
    assert len(before) == RUNS
    assert (result.inserted, result.conflicts) == (RUNS, 0)  # reported as before


def test_another_process_can_write_during_a_full_pass(
    conn: sqlite3.Connection, capsules: Path, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    load = capsule_loader.load_manifest_for_index
    written = 0

    def _load(capsule: Path) -> Any:
        nonlocal written
        other = sqlite3.connect(db, timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")  # "database is locked" while the pass holds it
            written += 1
            other.rollback()
        finally:
            other.close()
        return load(capsule)

    monkeypatch.setattr(capsule_loader, "load_manifest_for_index", _load)
    index_runs(capsules, conn, incremental=False)
    assert written == RUNS


def test_a_row_that_is_already_this_capsules_is_not_looked_up_on_disk(
    conn: sqlite3.Connection, capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked: list[object] = []
    owner = runs_cache._row_owner
    monkeypatch.setattr(runs_cache, "_row_owner", lambda p: looked.append(p) or owner(p))
    index_runs(capsules, conn, incremental=False)
    assert looked == []


@pytest.mark.parametrize(
    ("field", "value", "stored"),
    [
        ("status", "aborted", "aborted"),
        ("created_at", "2026-08-01T00:00:00Z", "2026-08-01T00:00:00Z"),
        ("finished_at", None, None),
        ("duration_ms", 1.5, 1.5),
        ("exit_code", 3, 3),
        ("model_call_count", 99, 99),
        ("tool_call_count", 7, 7),
        ("mutating_tool_count", 2, 2),
        ("command", ["other"], '["other"]'),
        ("novafabric_version", "0.123.0", "0.123.0"),
    ],
)
def test_a_changed_manifest_is_refreshed_and_only_that_row(
    conn: sqlite3.Connection, capsules: Path, field: str, value: Any, stored: Any
) -> None:
    before = {r[0]: r for r in _rows(conn)}
    _log_writes(conn)
    _write(capsules, 7, **{field: value})
    index_runs(capsules, conn, incremental=False)
    after = {r[0]: r for r in _rows(conn)}
    column = "command_json" if field == "command" else field
    row = conn.execute(f"SELECT {column} FROM runs_cache WHERE run_id = 'run-07'").fetchone()
    assert row[0] == stored
    assert {k for k in after if after[k] != before[k]} == {"run-07"}
    written = [tuple(r) for r in conn.execute("SELECT tbl, run_id FROM written")]
    # One write of the runs index; the content index reads the changed capsule again.
    assert [run for table, run in written if table == "runs_cache"] == ["run-07"]
    assert {run for _, run in written} == {"run-07"}


@pytest.mark.parametrize(
    "damage",
    [
        "UPDATE runs_cache SET status = 'success'",
        "UPDATE runs_cache SET duration_ms = NULL",
        "UPDATE runs_cache SET command_json = '[]'",
        "UPDATE runs_cache SET capsule_path = NULL",
        "UPDATE runs_cache SET capsule_path = '/gone/' || run_id",
        "DELETE FROM runs_cache WHERE run_id > 'run-06'",
    ],
)
def test_a_full_pass_still_repairs_a_wrong_index(
    conn: sqlite3.Connection, capsules: Path, damage: str
) -> None:
    before = _rows(conn)
    conn.execute(damage)
    conn.commit()
    assert _rows(conn) != before
    index_runs(capsules, conn, incremental=False)
    assert _rows(conn) == before


def test_a_capsule_removed_during_the_pass_leaves_no_row(
    conn: sqlite3.Connection, capsules: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    load = capsule_loader.load_manifest_for_index

    def _load(capsule: Path) -> Any:
        manifest = load(capsule)
        if capsule.name == "run-04":
            shutil.rmtree(capsule)
        return manifest

    monkeypatch.setattr(capsule_loader, "load_manifest_for_index", _load)
    assert index_runs(capsules, conn, incremental=False).inserted == RUNS - 1
    assert "run-04" not in {r[0] for r in _rows(conn)}
    assert len(_rows(conn)) == RUNS - 1
