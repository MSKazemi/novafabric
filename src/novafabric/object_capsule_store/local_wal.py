# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Local WAL (Write-Ahead Log) for deferred NovaSeal signing (adr-002, FR-06).

Atomicity invariant (adr-002):
- WAL writes MUST be fsync-durable before ``put_capsule()`` returns
  ``PENDING_SIGNATURE``.
- On host restart, drain WAL idempotently before accepting new traffic.
- WAL entries contain ``(capsule_uri, capsule_sha256, tenant, run_id,
  uploaded_at)`` — NEVER capsule payload bytes.

Storage: SQLite in WAL journal mode (stdlib ``sqlite3``).  No external
dependency.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric._sqlite_util import (
    add_column_if_missing,
    ensure_wal,
    refuse_database_in_sealed_capsule,
)
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.object_capsule_store.models import WalEntry

log = logging.getLogger(__name__)

_DDL = """
CREATE TABLE IF NOT EXISTS wal_entries (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    capsule_uri   TEXT    NOT NULL,
    capsule_sha256 TEXT   NOT NULL,
    tenant        TEXT    NOT NULL,
    run_id        TEXT    NOT NULL,
    uploaded_at   TEXT    NOT NULL,
    -- 0 = pending, 1 = drain complete, 2 = poisoned (dead-lettered)
    drained       INTEGER NOT NULL DEFAULT 0,
    attempts      INTEGER NOT NULL DEFAULT 0,  -- failed drain attempts
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_wal_undrained ON wal_entries (drained) WHERE drained = 0;
"""

# A WAL row that fails to drain this many times for a reason that is about the
# row itself (not NovaSeal, the store, the network or this database being
# unavailable) is dead-lettered so it stops being retried on every drain cycle.
DEFAULT_MAX_WAL_ATTEMPTS = 5

# Terminal ``drained`` state for a poisoned/dead-lettered row.
_DRAINED_POISONED = 2


class LocalWal:
    """SQLite-backed WAL for unsigned-uploaded capsules.

    Thread-safe: uses ``check_same_thread=False`` with per-call commits, and
    one lock per WAL so a statement and its commit are never interleaved
    with another thread's (the opt-in background drainer is such a thread).

    Args:
        db_path: Path to the SQLite database file.  If ``":memory:"`` is
                 given, an in-memory database is used (for tests only).
    """

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._lock = threading.Lock()
        try:
            refuse_database_in_sealed_capsule(self._db_path)
        except SealedCapsuleError as exc:
            # A store may be built inside an instrumented program: warn, never raise.
            log.warning(
                "WAL kept in memory, so pending signatures are lost when this "
                "process exits: %s",
                exc,
            )
            self._db_path = ":memory:"
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.execute("PRAGMA busy_timeout=5000")  # wait, don't fail, on lock
        ensure_wal(self._conn, what="signing WAL", required=False)
        self._conn.execute("PRAGMA synchronous=FULL")  # fsync on every commit
        self._conn.executescript(_DDL)
        self._migrate_add_attempts()
        self._migrate_add_put_metadata()
        self._migrate_add_drain_state()
        self._conn.commit()

    def _migrate_add_attempts(self) -> None:
        """Additive migration: add the ``attempts`` column to a pre-existing DB."""
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(wal_entries)")}
        if "attempts" not in cols:
            add_column_if_missing(
                self._conn, "wal_entries", "attempts", "INTEGER NOT NULL DEFAULT 0"
            )

    def _migrate_add_put_metadata(self) -> None:
        """Additive migration: the put metadata the drained chain commit must carry.

        Review storage-backup-02: without ``compression_dict_id`` the commit a
        drain wrote said "not compressed", so ``get_capsule`` returned the zstd
        frame as the capsule — and the hash, taken over the compressed bytes,
        still verified.
        """
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(wal_entries)")}
        if "compression_dict_id" not in cols:
            add_column_if_missing(self._conn, "wal_entries", "compression_dict_id", "TEXT")
        if "stats_json" not in cols:
            add_column_if_missing(self._conn, "wal_entries", "stats_json", "TEXT")

    def _migrate_add_drain_state(self) -> None:
        """Additive migration: what a later drain attempt needs to know about a row."""
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(wal_entries)")}
        if "requeued" not in cols:
            add_column_if_missing(
                self._conn, "wal_entries", "requeued", "INTEGER NOT NULL DEFAULT 0"
            )
        if "signed_leaf_json" not in cols:
            add_column_if_missing(self._conn, "wal_entries", "signed_leaf_json", "TEXT")

    # -----------------------------------------------------------------------
    # Write
    # -----------------------------------------------------------------------

    def _write(self, sql: str, params: tuple[object, ...]) -> sqlite3.Cursor:
        """Run one write statement and commit it, or leave nothing of it behind."""
        with self._lock:
            try:
                cur = self._conn.execute(sql, params)
                self._conn.commit()
            except sqlite3.Error:
                # A failed commit can leave the transaction open: this connection
                # would then read a change that was never saved.
                with contextlib.suppress(sqlite3.Error):
                    self._conn.rollback()
                raise
        return cur

    def enqueue(
        self,
        capsule_uri: str,
        capsule_sha256: str,
        tenant: str,
        run_id: str,
        *,
        compression_dict_id: str | None = None,
        stats: dict[str, Any] | None = None,
    ) -> int:
        """Enqueue a capsule for deferred NovaSeal signing.

        *compression_dict_id* and *stats* are kept so the drained chain commit
        records the put exactly as a direct put would.

        The write is fsync-durable before returning (PRAGMA synchronous=FULL).

        Returns:
            Row ID of the inserted WAL entry.
        """
        now_iso = datetime.now(tz=timezone.utc).isoformat()
        row_id = self._write(
            """
            INSERT INTO wal_entries (capsule_uri, capsule_sha256, tenant, run_id,
                                     uploaded_at, compression_dict_id, stats_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                capsule_uri, capsule_sha256, tenant, run_id, now_iso,
                compression_dict_id, json.dumps(stats) if stats else None,
            ),
        ).lastrowid
        log.debug("WAL enqueue: row_id=%d capsule_uri=%s", row_id, capsule_uri)
        return row_id  # type: ignore[return-value]

    # -----------------------------------------------------------------------
    # Read / drain
    # -----------------------------------------------------------------------

    def pending_entries(
        self, limit: int | None = None, *, after_id: int = 0, upto_id: int | None = None
    ) -> list[tuple[int, WalEntry]]:
        """Return undrained WAL entries as ``(row_id, WalEntry)`` tuples, oldest first.

        Args:
            limit: Return at most this many entries (``None``: all of them).
            after_id: Only rows with a higher id.
            upto_id: Only rows with this id or a lower one (``None``: no bound).

        Raises:
            ValueError: if *limit* is not ``None`` and below 1.
        """
        return self._entries(0, limit, after_id, upto_id)

    def newest_pending_id(self) -> int:
        """The highest row id still waiting, or 0 when none is."""
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(id) FROM wal_entries WHERE drained = 0"
            ).fetchone()
        return int(row[0] or 0)

    def poisoned_entries(self) -> list[tuple[int, WalEntry]]:
        """Return dead-lettered entries as ``(row_id, WalEntry)`` tuples, oldest first."""
        return self._entries(_DRAINED_POISONED, None)

    def _entries(
        self, state: int, limit: int | None, after_id: int = 0, upto_id: int | None = None
    ) -> list[tuple[int, WalEntry]]:
        # *state* is a module constant, written into the SQL so that the partial
        # index ``idx_wal_undrained`` still serves the pending query.
        sql = f"""
            SELECT id, capsule_uri, capsule_sha256, tenant, run_id, uploaded_at,
                   compression_dict_id, stats_json, requeued, signed_leaf_json
            FROM wal_entries
            WHERE drained = {state:d} AND id > ?
            """
        params: tuple[int, ...] = (after_id,)
        if upto_id is not None:
            sql += " AND id <= ?"
            params += (upto_id,)
        sql += " ORDER BY id"
        if limit is not None:
            if limit < 1:
                raise ValueError(f"limit must be >= 1 or None, got {limit!r}")
            sql += " LIMIT ?"
            params += (limit,)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            (row_id, capsule_uri, capsule_sha256, tenant, run_id, uploaded_at,
             compression_dict_id, stats_json, requeued, signed_leaf_json) = row
            result.append((
                row_id,
                WalEntry(
                    capsule_uri=capsule_uri,
                    capsule_sha256=capsule_sha256,
                    tenant=tenant,
                    run_id=run_id,
                    uploaded_at=uploaded_at,
                    compression_dict_id=compression_dict_id,
                    stats=json.loads(stats_json) if stats_json else {},
                    requeued=bool(requeued),
                    signed_leaf=json.loads(signed_leaf_json) if signed_leaf_json else None,
                ),
            ))
        return result

    def mark_drained(self, row_id: int) -> None:
        """Mark a WAL entry as successfully drained (signed + chain-committed)."""
        self._write("UPDATE wal_entries SET drained = 1 WHERE id = ?", (row_id,))
        log.debug("WAL drained: row_id=%d", row_id)

    def save_signed_leaf(self, row_id: int, leaf: dict[str, str]) -> None:
        """Keep the NovaSeal leaf of a row, so a later attempt does not sign again."""
        self._write(
            "UPDATE wal_entries SET signed_leaf_json = ? WHERE id = ?",
            (json.dumps(leaf), row_id),
        )

    def record_failure(self, row_id: int) -> int:
        """Increment the drain-attempt counter for a row; return the new count."""
        self._write("UPDATE wal_entries SET attempts = attempts + 1 WHERE id = ?", (row_id,))
        with self._lock:
            row = self._conn.execute(
                "SELECT attempts FROM wal_entries WHERE id = ?", (row_id,)
            ).fetchone()
        return int(row[0]) if row else 0

    def mark_poisoned(self, row_id: int) -> None:
        """Dead-letter a row: exclude it from ``pending_entries`` until it is requeued."""
        self._write(
            "UPDATE wal_entries SET drained = ? WHERE id = ?", (_DRAINED_POISONED, row_id)
        )
        log.warning("WAL poisoned (dead-lettered): row_id=%d", row_id)

    def requeue_poisoned(self, row_id: int | None = None) -> int:
        """Make dead-lettered rows pending again, with their attempts reset.

        Args:
            row_id: Requeue only this row (``None``: every dead-lettered row).

        Returns:
            Number of rows requeued; 0 if *row_id* is not a dead-lettered row.
        """
        sql = "UPDATE wal_entries SET drained = 0, attempts = 0, requeued = 1 WHERE drained = ?"
        params: tuple[int, ...] = (_DRAINED_POISONED,)
        if row_id is not None:
            sql += " AND id = ?"
            params += (row_id,)
        requeued = self._write(sql, params).rowcount
        if requeued:
            log.info("WAL requeued %d dead-lettered row(s)", requeued)
        return requeued

    def poisoned_count(self) -> int:
        """Number of dead-lettered rows (for observability/alerting)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM wal_entries WHERE drained = ?", (_DRAINED_POISONED,)
            ).fetchone()
        return int(row[0])

    def pending_count(self) -> int:
        """Return the number of undrained entries (served by ``idx_wal_undrained``)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM wal_entries WHERE drained = 0"
            ).fetchone()
        return int(row[0])

    def oldest_pending_uploaded_at(self) -> str | None:
        """Return ``uploaded_at`` (ISO-8601 UTC) of the oldest undrained entry, or ``None``."""
        with self._lock:
            row = self._conn.execute(
                "SELECT uploaded_at FROM wal_entries WHERE drained = 0 ORDER BY id LIMIT 1"
            ).fetchone()
        return str(row[0]) if row else None

    def total_count(self) -> int:
        """Return the total number of entries (drained + undrained)."""
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM wal_entries").fetchone()
        return int(row[0])

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "LocalWal":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
