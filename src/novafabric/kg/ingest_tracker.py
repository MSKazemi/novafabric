"""SQLite-backed tracker for KG auto-ingest state.

Stores the set of capsule directory paths that have already been ingested so
that the auto-ingest loop survives `nova serve` restarts without re-processing
every capsule on each boot. Re-ingesting a capsule is safe without it — each
capsule's contribution to an edge replaces its earlier one
(:mod:`novafabric.kg.capsule_ingest`) — but wasteful at scale.

Schema (single table, no migrations required):
  CREATE TABLE IF NOT EXISTS ingest_state (
      capsule_path TEXT PRIMARY KEY,
      ingested_at  TEXT NOT NULL  -- ISO-8601 UTC
  )

A second table, ``left_out``, names the capsules whose ingest ended the worker process.
They are not tried again by themselves, so whoever reads the graph's status is told.
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from novafabric._sqlite_util import (
    connect_sqlite,
    ensure_wal,
    refuse_database_in_sealed_capsule,
)

logger = logging.getLogger(__name__)

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS ingest_state (
    capsule_path TEXT PRIMARY KEY,
    ingested_at  TEXT NOT NULL
);
"""
_LEFT_OUT_SQL = """
CREATE TABLE IF NOT EXISTS left_out (
    capsule_path TEXT PRIMARY KEY,
    reason       TEXT NOT NULL,
    since        TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class LeftOutCapsule:
    """A capsule that is not in the graph because ingesting it ended the worker."""

    capsule_path: str
    reason: str
    since: str


def _tracker_path(store_path: Path) -> Path:
    return store_path.parent / "ingest_tracker.db"


def _left_out_rows(conn: sqlite3.Connection) -> list[LeftOutCapsule]:
    rows = conn.execute("SELECT capsule_path, reason, since FROM left_out ORDER BY capsule_path")
    return [LeftOutCapsule(*row) for row in rows.fetchall()]


def read_left_out(store_path: Path) -> list[LeftOutCapsule]:
    """The capsules left out of the graph at *store_path*. Creates nothing."""
    tracker = _tracker_path(store_path)
    if not tracker.is_file():
        return []
    with closing(connect_sqlite(tracker)) as conn:
        known = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'left_out'").fetchone()
        return _left_out_rows(conn) if known else []


def note_ingested(store_path: Path, capsule_path: str) -> None:
    """End the record of a capsule left out, now that another program ingested it."""
    if any(row.capsule_path == capsule_path for row in read_left_out(store_path)):
        with closing(IngestTracker(_tracker_path(store_path))) as tracker:
            tracker.mark(capsule_path)


def forget_tracked_capsules(store_path: Path) -> None:
    """Empty the tracker beside *store_path*, which is about to be created.

    A new store holds no capsule, so rows left by a deleted one would make every
    ingest skip its capsule and report success over an empty graph.
    """
    tracker = _tracker_path(store_path)
    if not tracker.is_file():
        return
    conn = connect_sqlite(tracker)
    try:
        with conn:
            conn.execute(_CREATE_SQL)
            conn.execute("DELETE FROM ingest_state")
            conn.execute(_LEFT_OUT_SQL)
            conn.execute("DELETE FROM left_out")
    finally:
        conn.close()


class IngestTracker:
    """Thread-safe SQLite-backed set of already-ingested capsule directory paths."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        refuse_database_in_sealed_capsule(self._db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = connect_sqlite(str(self._db_path), check_same_thread=False)
        ensure_wal(self._conn, what="ingest tracker", required=False)
        self._conn.execute(_CREATE_SQL)
        self._conn.execute(_LEFT_OUT_SQL)
        self._conn.commit()

    @contextmanager
    def _tx(self):  # type: ignore[no-untyped-def]
        """Yield the connection inside a transaction; commit on exit, rollback on error."""
        try:
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def contains(self, capsule_path: str) -> bool:
        """Return True if *capsule_path* was already successfully ingested."""
        row = self._conn.execute(
            "SELECT 1 FROM ingest_state WHERE capsule_path = ?", (capsule_path,)
        ).fetchone()
        return row is not None

    def mark(self, capsule_path: str) -> None:
        """Record that *capsule_path* has been ingested (idempotent INSERT OR REPLACE)."""
        now = datetime.now(timezone.utc).isoformat()
        with self._tx():
            self._conn.execute(
                "INSERT OR REPLACE INTO ingest_state (capsule_path, ingested_at) VALUES (?, ?)",
                (capsule_path, now),
            )
            self._conn.execute("DELETE FROM left_out WHERE capsule_path = ?", (capsule_path,))

    def leave_out(self, capsule_path: str, reason: str) -> None:
        """Record that ingesting *capsule_path* ended the worker, and why."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._tx():
            self._conn.execute(
                "INSERT OR REPLACE INTO left_out (capsule_path, reason, since) VALUES (?, ?, ?)",
                (capsule_path, reason, now),
            )

    def is_left_out(self, capsule_path: str) -> bool:
        """Whether *capsule_path* was left out and has not been ingested since."""
        row = self._conn.execute(
            "SELECT 1 FROM left_out WHERE capsule_path = ?", (capsule_path,)
        ).fetchone()
        return row is not None

    def left_out(self) -> list[LeftOutCapsule]:
        """Every capsule left out, by path."""
        return _left_out_rows(self._conn)

    def all_paths(self) -> list[str]:
        """Return all tracked capsule paths (for diagnostics)."""
        rows = self._conn.execute("SELECT capsule_path FROM ingest_state").fetchall()
        return [r[0] for r in rows]

    def count(self) -> int:
        """Return the number of tracked capsule paths."""
        row = self._conn.execute("SELECT COUNT(*) FROM ingest_state").fetchone()
        return int(row[0]) if row else 0

    def close(self) -> None:
        """Close the SQLite connection."""
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001
            pass
