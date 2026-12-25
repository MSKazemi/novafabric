"""SQLite-backed store for signed promotion policy bundles.

Uses the same SQLite database as MerkleLog (promote_policy table).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from novafabric._sqlite_snapshot import NoWriteReader
from novafabric._sqlite_util import (
    connect_sqlite,
    ensure_wal,
    refuse_database_in_sealed_capsule,
)
from novafabric._stored_record import reading_stored_record
from novafabric.promote.exceptions import PolicyNotFoundError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS promote_policy (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace   TEXT    NOT NULL DEFAULT 'default',
    version     INTEGER NOT NULL,
    bundle_json TEXT    NOT NULL,
    created_at  TEXT    NOT NULL
);
"""


def _has_policy_table(connection: sqlite3.Connection) -> bool:
    query = "SELECT 1 FROM sqlite_master WHERE name = 'promote_policy'"
    return connection.execute(query).fetchone() is not None


class PolicyStore:
    """Stores signed policy bundles in a SQLite database.

    With *read_only* (verification) no file, table or side file is created or
    changed; a database or table that is not there reads as holding no policy.
    """

    def __init__(self, db_path: Path, *, read_only: bool = False) -> None:
        self._reader: NoWriteReader | None = None
        if read_only:
            if db_path.exists():
                reader = NoWriteReader(db_path)
                if reader.read(_has_policy_table):
                    self._reader, self._conn = reader, reader.connection
                    return
                reader.close()
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._conn.executescript(_SCHEMA)
            return
        refuse_database_in_sealed_capsule(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = connect_sqlite(str(db_path), check_same_thread=False)
        ensure_wal(self._conn, what="promotion policy database", required=False)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        if self._reader is not None:
            self._reader.close()
        else:
            self._conn.close()

    def _query(self, sql: str, params: tuple[object, ...] = ()) -> list[Any]:
        if self._reader is None:
            return self._conn.execute(sql, params).fetchall()
        return self._reader.read(lambda connection: connection.execute(sql, params).fetchall())

    def get_latest_created_at(self, namespace: str = "default") -> str:
        """When the latest bundle of *namespace* was stored, or ``""`` when there is none."""
        rows = self._query(
            "SELECT created_at FROM promote_policy WHERE namespace = ? "
            "ORDER BY version DESC LIMIT 1",
            (namespace,),
        )
        return str(rows[0][0]) if rows else ""

    def put(self, bundle_json: str, namespace: str = "default") -> int:
        """Insert a new policy bundle and return its version number (= row id)."""
        created_at = datetime.now(UTC).isoformat()
        with self._conn:
            cursor = self._conn.execute(
                "INSERT INTO promote_policy (namespace, version, bundle_json, created_at) "
                "VALUES (?, 0, ?, ?)",
                (namespace, bundle_json, created_at),
            )
            row_id = cursor.lastrowid
            # Update version to equal the row id so it's auto-assigned and stable
            self._conn.execute(
                "UPDATE promote_policy SET version = ? WHERE id = ?",
                (row_id, row_id),
            )
        return row_id  # type: ignore[return-value]

    def get_by_version(self, version: int, namespace: str = "default") -> str:
        """Return bundle_json for the given version; raises PolicyNotFoundError."""
        rows = self._query(
            "SELECT bundle_json FROM promote_policy WHERE version = ? AND namespace = ?",
            (version, namespace),
        )
        row = rows[0] if rows else None
        if row is None:
            raise PolicyNotFoundError(
                f"No policy version {version} in namespace {namespace!r}"
            )
        return str(row[0])

    def get_active_at(self, timestamp: datetime, namespace: str = "default") -> str:
        """Return bundle_json for highest version where created_at <= timestamp."""
        ts_str = timestamp.isoformat()
        rows = self._query(
            "SELECT bundle_json FROM promote_policy "
            "WHERE namespace = ? AND created_at <= ? "
            "ORDER BY version DESC LIMIT 1",
            (namespace, ts_str),
        )
        row = rows[0] if rows else None
        if row is None:
            raise PolicyNotFoundError(
                f"No policy active at {ts_str!r} in namespace {namespace!r}"
            )
        return str(row[0])

    def get_latest(self, namespace: str = "default") -> str:
        """Return bundle_json for the highest version number."""
        rows = self._query(
            "SELECT bundle_json FROM promote_policy "
            "WHERE namespace = ? ORDER BY version DESC LIMIT 1",
            (namespace,),
        )
        row = rows[0] if rows else None
        if row is None:
            raise PolicyNotFoundError(
                f"No policy found in namespace {namespace!r}"
            )
        return str(row[0])

    def get_latest_version(self, namespace: str = "default") -> int:
        """Return the version number of the latest policy."""
        rows = self._query(
            "SELECT version FROM promote_policy "
            "WHERE namespace = ? ORDER BY version DESC LIMIT 1",
            (namespace,),
        )
        row = rows[0] if rows else None
        if row is None:
            raise PolicyNotFoundError(
                f"No policy found in namespace {namespace!r}"
            )
        with reading_stored_record("the stored promotion policy"):
            return int(row[0])

    def list_all(
        self, namespace: str | None = None, limit: int | None = None
    ) -> list[dict[str, object]]:
        """Return all policy rows as dicts (version, namespace, created_at).

        If *namespace* is None all namespaces are returned, ordered by
        namespace then version descending. *limit* rows at most, when given.
        """
        most = -1 if limit is None else limit
        if namespace is not None:
            rows = self._query(
                "SELECT version, namespace, created_at FROM promote_policy "
                "WHERE namespace = ? ORDER BY version DESC LIMIT ?",
                (namespace, most),
            )
        else:
            rows = self._query(
                "SELECT version, namespace, created_at FROM promote_policy "
                "ORDER BY namespace, version DESC LIMIT ?",
                (most,),
            )
        return [{"version": r[0], "namespace": r[1], "created_at": r[2]} for r in rows]
