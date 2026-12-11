from __future__ import annotations

import sqlite3
from pathlib import Path

from novafabric.registry.store import get_db_path
from novafabric.storage._base import StorageInfo
from novafabric.storage._sqlite_ro import compare_sqlite_read_only, sqlite_ro_uri

_KNOWN_TABLES = (
    "assets",
    "eval_results",
    "lineage_nodes",
    "lineage_edges",
)


class SQLiteBackend:
    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path or get_db_path()

    def info(self) -> StorageInfo:
        """Describe the database **without changing anything on disk**.

        ``nova doctor --check-storage`` calls this. It used to open the file through
        the registry store's ``get_connection``, which creates the parent directory,
        switches the file to WAL (rewriting its header) and leaves ``-wal`` / ``-shm``
        sidecars behind. A missing database is now reported as such (it would be
        created on first use), and an existing one is read through a read-only URI.

        Raises:
            StorageReadError: the database exists but could not be read (only a
                missing table is reported as absent).
        """
        if not self._db_path.exists():
            return StorageInfo(
                backend="sqlite",
                db_path=str(self._db_path),
                schema_version=None,
                row_counts={},
                migration_pending=None,
                db_exists=False,
            )

        conn = sqlite3.connect(sqlite_ro_uri(self._db_path), uri=True, timeout=2)
        try:
            schema_version = _read_schema_version(conn)
            row_counts = _read_row_counts(conn)
        finally:
            conn.close()
        migration_pending = _check_migration_pending(self._db_path)

        return StorageInfo(
            backend="sqlite",
            db_path=str(self._db_path),
            schema_version=schema_version,
            row_counts=row_counts,
            migration_pending=migration_pending,
            db_exists=True,
        )


class StorageReadError(RuntimeError):
    """The database exists but a read failed for a reason other than a missing table.

    Raised instead of reporting the database as empty: ``info()`` used to catch every
    ``OperationalError`` (a locked file, a disk I/O error, a ``-shm`` sidecar the
    caller cannot open) and show "not initialised" / "No tables found" with exit 0.
    Every caller already turns an exception from ``info()`` into a failed check.
    """


def _is_missing_table(exc: sqlite3.OperationalError) -> bool:
    return "no such table" in str(exc).lower()


def _read_schema_version(conn: sqlite3.Connection) -> int | None:
    try:
        row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    except sqlite3.OperationalError as exc:
        if _is_missing_table(exc):
            return None
        raise StorageReadError(f"registry database could not be read: {exc}") from exc
    if row and row[0] is not None:
        return int(row[0])
    return None


def _read_row_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Row count per known table; a table that does not exist is left out.

    Any other read failure raises :class:`StorageReadError`: a table that exists but
    could not be counted is unknown, not absent.
    """
    counts: dict[str, int] = {}
    for table in _KNOWN_TABLES:
        try:
            row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()  # noqa: S608
        except sqlite3.OperationalError as exc:
            if _is_missing_table(exc):
                continue
            raise StorageReadError(f"registry database could not be read: {exc}") from exc
        if row:
            counts[table] = int(row[0])
    return counts


def _check_migration_pending(db_path: Path) -> bool | None:
    """Registry-track head comparison via the shared comparator (ADR-0211 D1).

    True = migrations pending (behind head, or never stamped); False = at
    head; None = not determinable (unreadable DB, unresolvable head, or a
    foreign/ahead stamp this build cannot reason about).
    """
    from novafabric.server import schema_skew  # noqa: PLC0415

    # The read-only twin of ``schema_skew.compare_revisions("sqlite", ...)``: the
    # server's own comparator opens ``mode=ro``, which still creates WAL sidecars.
    status = compare_sqlite_read_only(db_path).status
    if status == schema_skew.STATUS_OK:
        return False
    if status in (schema_skew.STATUS_BEHIND, schema_skew.STATUS_UNSTAMPED):
        return True
    return None  # ahead_or_foreign / unknown — "pending" would misdescribe it
