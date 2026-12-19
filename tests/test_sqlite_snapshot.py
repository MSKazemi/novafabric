"""The no-write SQLite reader: rollback-journal locking, and a bounded wait for WAL copies."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from novafabric import _sqlite_snapshot
from novafabric._sqlite_snapshot import NoWriteReader


def _database(path: Path, *, journal_mode: str) -> sqlite3.Connection:
    writer = sqlite3.connect(path, isolation_level=None)
    writer.execute(f"PRAGMA journal_mode={journal_mode}")
    writer.execute("CREATE TABLE t (x INTEGER)")
    writer.execute("INSERT INTO t VALUES (1)")
    return writer


def test_a_rollback_journal_database_is_read_under_sqlites_own_locks(tmp_path: Path) -> None:
    writer = _database(tmp_path / "store.db", journal_mode="DELETE")
    writer.execute("BEGIN EXCLUSIVE")
    writer.execute("INSERT INTO t VALUES (2)")

    reader = NoWriteReader(tmp_path / "store.db").connection
    reader.execute("PRAGMA busy_timeout=0")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        reader.execute("SELECT x FROM t").fetchall()
    writer.execute("COMMIT")

    assert reader.execute("SELECT x FROM t").fetchall() == [(1,), (2,)]
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        reader.execute("DELETE FROM t")
    reader.close()
    writer.close()
    assert [p.name for p in tmp_path.iterdir()] == ["store.db"]


def test_a_database_that_never_holds_still_is_an_error_not_a_hang(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _database(tmp_path / "store.db", journal_mode="WAL")  # a -wal: the copy path
    monkeypatch.setattr(_sqlite_snapshot, "_copy_once", lambda db, target: False)
    monkeypatch.setattr(_sqlite_snapshot, "_DEADLINE_SECONDS", 0.05)

    with pytest.raises(OSError, match="kept changing"):
        NoWriteReader(tmp_path / "store.db")
    writer.close()
