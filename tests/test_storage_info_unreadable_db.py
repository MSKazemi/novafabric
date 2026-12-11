"""An existing SQLite registry that cannot be read is not reported as empty.

``SQLiteBackend.info`` caught every ``sqlite3.OperationalError`` while reading the
schema version and the row counts. A locked file, a disk I/O error, or a WAL
``-shm`` sidecar the caller may not open (an operator running ``nova doctor``
against a service user's live registry) therefore produced ``schema_version=None``
and ``row_counts={}``: ``nova doctor --check-storage`` printed "not initialised" and
"No tables found" and exited 0. Only a missing table means absent; any other read
failure now raises ``StorageReadError``, which every caller of ``info()`` already
turns into a failed check.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.storage import _sqlite
from novafabric.storage._sqlite import SQLiteBackend, StorageReadError

runner = CliRunner()


class _FailingConn:
    """A connection whose every query fails with *message*."""

    def __init__(self, message: str) -> None:
        self.message = message
        self.closed = False

    def execute(self, sql: str, *args: Any) -> Any:
        raise sqlite3.OperationalError(self.message)

    def close(self) -> None:
        self.closed = True


def _make_db(db: Path) -> None:
    conn = sqlite3.connect(str(db))
    conn.executescript(
        "CREATE TABLE schema_version (version INTEGER PRIMARY KEY);"
        "INSERT INTO schema_version VALUES (4);"
        "CREATE TABLE assets (id TEXT PRIMARY KEY);"
    )
    conn.commit()
    conn.close()


def _fail_reads_of(
    monkeypatch: pytest.MonkeyPatch, db: Path, message: str
) -> list[_FailingConn]:
    """Make every connection to *db* fail its reads; other databases are untouched."""
    real_connect = sqlite3.connect
    opened: list[_FailingConn] = []

    def connect(target: Any, *args: Any, **kwargs: Any) -> Any:
        if str(target).startswith(db.resolve().as_uri()):
            conn = _FailingConn(message)
            opened.append(conn)
            return conn
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(_sqlite.sqlite3, "connect", connect)
    return opened


# -- unit: the two readers ---------------------------------------------------


@pytest.mark.parametrize(
    "message",
    ["database is locked", "disk I/O error", "unable to open database file"],
)
def test_schema_version_read_failure_raises(message: str) -> None:
    with pytest.raises(StorageReadError, match=message):
        _sqlite._read_schema_version(_FailingConn(message))  # type: ignore[arg-type]


def test_row_count_read_failure_raises() -> None:
    with pytest.raises(StorageReadError, match="disk I/O error"):
        _sqlite._read_row_counts(_FailingConn("disk I/O error"))  # type: ignore[arg-type]


def test_missing_tables_are_still_absent() -> None:
    conn = _FailingConn("no such table: schema_version")
    assert _sqlite._read_schema_version(conn) is None  # type: ignore[arg-type]
    conn.message = "no such table: assets"
    assert _sqlite._read_row_counts(conn) == {}  # type: ignore[arg-type]


def test_missing_table_message_is_matched_case_insensitively() -> None:
    conn = _FailingConn("No Such Table: schema_version")
    assert _sqlite._read_schema_version(conn) is None  # type: ignore[arg-type]


# -- info() ------------------------------------------------------------------


def test_info_of_an_unreadable_db_raises_and_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "registry.db"
    _make_db(db)
    opened = _fail_reads_of(monkeypatch, db, "unable to open database file")

    with pytest.raises(StorageReadError, match="could not be read"):
        SQLiteBackend(db).info()

    assert len(opened) == 1
    assert opened[0].closed


def test_info_of_a_readable_db_is_unchanged(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    _make_db(db)

    info = SQLiteBackend(db).info()

    assert info.schema_version == 4
    assert info.row_counts == {"assets": 0}
    assert info.db_exists is True


# -- CLI ---------------------------------------------------------------------


def test_doctor_check_storage_fails_on_an_unreadable_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "registry.db"
    _make_db(db)
    _fail_reads_of(monkeypatch, db, "unable to open database file")

    result = runner.invoke(
        app, ["doctor", "--check-storage", "--db-path", str(db)], env={"COLUMNS": "200"}
    )

    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 1, result.output
    assert "could not be read" in result.output
    assert "not initialised" not in result.output
    assert "No tables found" not in result.output
