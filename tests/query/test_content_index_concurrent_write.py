"""Two writers replacing one run's documents must not corrupt the FTS index."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from novafabric.query import content_index as ci

pytestmark = pytest.mark.skipif(not ci.fts5_available(), reason="SQLite without FTS5")


def _docs(text: str) -> list[ci.Doc]:
    return [ci.Doc("r1", "trace", "trace.jsonl", 1, text)]


def _check(db: Path) -> list[str]:
    conn = sqlite3.connect(db)
    try:
        conn.execute("INSERT INTO capsule_fts(capsule_fts, rank) VALUES('integrity-check', 1)")
        return [r[0] for r in conn.execute("SELECT text FROM capsule_docs")]
    finally:
        conn.close()


@pytest.mark.parametrize("operation", ["reindex", "delete"])
def test_second_writer_waits_for_the_first(tmp_path: Path, operation: str) -> None:
    db = tmp_path / "registry.db"
    setup = sqlite3.connect(db)
    ci.index_docs(setup, "r1", _docs("alpha beta"))
    setup.close()
    second_done = threading.Event()
    threads: list[threading.Thread] = []

    def second_writer() -> None:
        conn = sqlite3.connect(db, timeout=30)
        try:
            ci.index_docs(conn, "r1", _docs("gamma delta"))
        finally:
            conn.close()
            second_done.set()

    class Interleaved(sqlite3.Connection):
        """Lets the second writer run between the first one's read and its writes."""

        def execute(self, sql: str, *args: Any) -> Any:
            cursor = super().execute(sql, *args)
            if not sql.startswith("SELECT doc_id, text") or threads:
                return cursor
            rows = cursor.fetchall()
            threads.append(threading.Thread(target=second_writer))
            threads[0].start()
            second_done.wait(1.0)
            return super().execute(
                "SELECT ? AS doc_id, ? AS text", rows[0]
            )

    first = sqlite3.connect(db, factory=Interleaved, timeout=30)
    try:
        if operation == "reindex":
            ci.index_docs(first, "r1", _docs("epsilon zeta"))
        else:
            ci.delete_run(first, "r1")
    finally:
        first.close()
    threads[0].join(timeout=60)

    assert _check(db) == ["gamma delta"]
