"""``read_registry`` answers from every state of the file and changes none of them."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from novafabric.registry.labels import ensure_label_schema, get_label, set_label
from novafabric.registry.read_only import read_registry
from novafabric.registry.store import get_connection, init_schema

_SCHEMAS = (init_schema, ensure_label_schema)
_COUNT = "SELECT COUNT(*) FROM assets"


def _add_asset(conn: sqlite3.Connection, version: str) -> None:
    init_schema(conn)
    conn.execute(
        "INSERT INTO assets (id, name, asset_type, version, status, spec_json, created_at) "
        "VALUES (?, 'triage', 'dataset', ?, 'development', '{}', '2026-01-01T00:00:00+00:00')",
        (f"id-{version}", version),
    )
    conn.commit()


def _files(folder: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(folder.iterdir())}


def _count(db: Path) -> int:
    count: int = read_registry(db, _SCHEMAS, lambda c: c.execute(_COUNT).fetchone()[0])
    return count


def test_a_missing_registry_reads_empty_and_is_not_created(tmp_path: Path) -> None:
    assert _count(tmp_path / "home" / "registry.db") == 0
    assert list(tmp_path.iterdir()) == []


def test_an_idle_registry_gets_no_side_files(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    conn = get_connection(db)
    _add_asset(conn, "1.0.0")
    conn.close()
    before = _files(tmp_path)
    assert list(before) == ["registry.db"], "the registry was not idle to begin with"

    assert _count(db) == 1
    assert _files(tmp_path) == before


def test_a_registry_in_use_shows_what_is_not_checkpointed(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    writer = get_connection(db)
    try:
        _add_asset(writer, "1.0.0")
        before = _files(tmp_path)
        assert before["registry.db-wal"][0], "nothing is waiting in the WAL"

        assert _count(db) == 1

        after = _files(tmp_path)
        assert list(after) == list(before)
        # The -shm is the lock and index memory of the connections, not stored data.
        for name in ("registry.db", "registry.db-wal"):
            assert after[name] == before[name]
    finally:
        writer.close()


def test_side_files_a_crash_left_are_read_and_kept(tmp_path: Path) -> None:
    live, crashed = tmp_path / "live", tmp_path / "crashed"
    live.mkdir()
    crashed.mkdir()
    writer = get_connection(live / "registry.db")
    try:
        _add_asset(writer, "1.0.0")
        for file in live.iterdir():
            shutil.copy2(file, crashed / file.name)
    finally:
        writer.close()
    before = _files(crashed)
    assert len(before) == 3

    assert _count(crashed / "registry.db") == 1
    assert _files(crashed) == before


@pytest.mark.parametrize("in_use", [False, True])
def test_a_missing_table_reads_empty_and_is_not_created(tmp_path: Path, in_use: bool) -> None:
    db = tmp_path / "registry.db"
    writer = get_connection(db)
    _add_asset(writer, "1.0.0")
    if not in_use:
        writer.close()
    sql = "SELECT COUNT(*) FROM asset_label_history WHERE label = 'x' AND rowid > 0"

    assert read_registry(db, _SCHEMAS, lambda c: c.execute(sql).fetchone()[0]) == 0

    writer.close()
    with sqlite3.connect(db) as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert "assets" in names
    assert "asset_label_history" not in names


@pytest.mark.parametrize("state", ["missing", "idle", "in use"])
def test_the_connection_cannot_write(tmp_path: Path, state: str) -> None:
    db = tmp_path / "registry.db"
    writer = None
    if state != "missing":
        writer = get_connection(db)
        _add_asset(writer, "1.0.0")
        if state == "idle":
            writer.close()

    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        read_registry(db, _SCHEMAS, lambda c: c.execute("DELETE FROM assets"))
    if writer is not None:
        writer.close()
        assert _count(db) == 1


def test_a_library_reader_answers_alike_on_both_connections(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    conn = get_connection(db)
    _add_asset(conn, "1.0.0")
    conn.close()
    set_label("triage", "production", "1.0.0", db_path=db)

    shown = read_registry(db, _SCHEMAS, lambda c: get_label("triage", "production", conn=c))

    assert shown == get_label("triage", "production", db_path=db)
    assert shown["target_version"] == "1.0.0"
