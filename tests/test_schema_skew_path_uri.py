"""The schema-skew guard reads a SQLite registry whose path holds URI characters.

The stamp was read through ``f"file:{path}?mode=ro"``. A ``#`` or ``?`` in a
directory name ended the URI path early, so SQLite opened a different path
read-write, created an empty database there, and the guard reported a stamped
registry as ``unstamped`` (no skew check at all).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from novafabric.migrations import registry_track
from novafabric.server.schema_skew import compare_revisions

SQLITE_HEAD = registry_track.script_head("sqlite")


def _stamp(db: Path, revision: str) -> Path:
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE alembic_version (version_num TEXT NOT NULL)")
    conn.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
    conn.commit()
    conn.close()
    return db


@pytest.mark.parametrize("dirname", ["run#2", "what?mode=rw", "100%25", "a b"])
def test_a_stamped_registry_is_read_whatever_its_directory_is_called(
    tmp_path: Path, dirname: str
) -> None:
    assert SQLITE_HEAD is not None, "checkout must resolve the sqlite head"
    db = _stamp(tmp_path / dirname / "registry.db", SQLITE_HEAD)

    report = compare_revisions("sqlite", db)

    assert report.status == "ok", report
    assert report.db_revision == SQLITE_HEAD


def test_reading_the_stamp_creates_no_stray_database(tmp_path: Path) -> None:
    db = _stamp(tmp_path / "run#2" / "registry.db", "deadbeef0000")
    before = sorted(p.name for p in tmp_path.iterdir())

    report = compare_revisions("sqlite", db)

    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert report.db_revision == "deadbeef0000"
