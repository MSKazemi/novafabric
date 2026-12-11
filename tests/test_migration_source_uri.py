"""The SQLite-to-Postgres migration reads its source whatever the path is called.

``_open_sqlite`` used ``f"file:{source}?mode=ro"``. A ``#`` or ``?`` in a
directory name ended the URI path early and dropped ``mode=ro``, so SQLite
created an empty database at the shorter path and the migration read zero rows
from it, then reported success.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from novafabric.storage._migration import _open_sqlite


def _source(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE marker (v TEXT)")
    conn.execute("INSERT INTO marker VALUES ('kept')")
    conn.commit()
    conn.close()
    return path


@pytest.mark.parametrize("dirname", ["run#2", "a?b", "100%25", "with space"])
def test_the_source_is_read_from_its_real_path(tmp_path: Path, dirname: str) -> None:
    src = _source(tmp_path / dirname / "registry.db")
    before = sorted(p.name for p in tmp_path.iterdir())

    conn = _open_sqlite(src)
    try:
        rows = conn.execute("SELECT v FROM marker").fetchall()
    finally:
        conn.close()

    assert [r[0] for r in rows] == ["kept"]
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_the_source_stays_read_only(tmp_path: Path) -> None:
    src = _source(tmp_path / "run#2" / "registry.db")

    conn = _open_sqlite(src)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("INSERT INTO marker VALUES ('written')")
    finally:
        conn.close()
