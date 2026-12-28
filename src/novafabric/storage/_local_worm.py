from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import cast
from urllib.parse import quote

from pydantic import ValidationError

from novafabric._sqlite_util import refuse_database_in_sealed_capsule

from .worm import (
    IntegrityResult,
    WormContentConflictError,
    WormContentMismatchError,
    WormEntry,
    WormReceipt,
)

#: Seconds a read waits for another connection's lock before reporting the
#: database unreadable (SQLite's own default is 5 s).
READ_BUSY_TIMEOUT_S = 2.0

_TABLE = "worm_capsules"

#: ``locked_until`` that :func:`read_worm_entries` reports for a row holding a legal
#: hold (:meth:`LocalWormAdapter.lock`): a hold has no expiry, so the row stays locked
#: after its retention date passes.
HELD_INDEFINITELY = datetime.max.replace(tzinfo=timezone.utc)


class WormDatabaseUnreadableError(Exception):
    """A local WORM database exists but cannot be read as one."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


def _unchecked() -> None:
    return None


def read_worm_entries(
    db_path: Path, *, check: Callable[[], None] = _unchecked
) -> list[WormEntry]:
    """Every entry of the WORM database at *db_path*, read without writing to it.

    :class:`LocalWormAdapter` creates its table when it opens a file, so opening a
    zero-byte or foreign SQLite file through it turns that file into a valid, empty
    WORM database and its locks are lost. Deletion checks read through this function
    instead: the file is opened read-only, the ``worm_capsules`` table must already
    exist and every row must parse.

    ``locked_until`` is the row's effective lock: a row with a legal hold
    (non-empty ``hold_ids``, set by :meth:`LocalWormAdapter.lock`) reads as
    :data:`HELD_INDEFINITELY`, because a hold does not end with the retention period.
    Only the stored retention date was read before, so a held capsule became
    deletable once that date passed.

    Raises:
        WormDatabaseUnreadableError: the path is missing, not a regular file, empty,
            not SQLite, has no ``worm_capsules`` table, holds a row that does not
            parse, cannot be opened (permission denied) or stays locked by another
            connection for :data:`READ_BUSY_TIMEOUT_S`.
    """
    try:
        if not db_path.is_file():
            present = db_path.is_symlink() or db_path.exists()
            raise WormDatabaseUnreadableError(
                db_path,
                "not a regular file (a directory, special file or dangling symbolic link)"
                if present
                else "missing or not accessible",
            )
        if db_path.stat().st_size == 0:
            raise WormDatabaseUnreadableError(db_path, "empty file (0 bytes)")
        uri = f"file:{quote(str(db_path.resolve()))}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=READ_BUSY_TIMEOUT_S)
        try:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (_TABLE,)
            ).fetchone()
            if has_table is None:
                raise WormDatabaseUnreadableError(db_path, f"no {_TABLE} table")
            columns = {c[1] for c in conn.execute(f"PRAGMA table_info({_TABLE})")}
            # Every table this adapter creates has hold_ids; one without it holds no hold.
            holds = "hold_ids" if "hold_ids" in columns else "''"
            rows = conn.execute(
                f"SELECT capsule_id, locked_until, length(data), {holds} FROM {_TABLE}"  # noqa: S608
            ).fetchall()
        finally:
            conn.close()
        entries = []
        for r in rows:
            check()
            # Parsed even when held, so a damaged timestamp still fails closed.
            retained_until = datetime.fromisoformat(r[1])
            entries.append(
                WormEntry(
                    capsule_id=r[0],
                    locked_until=HELD_INDEFINITELY if r[3] else retained_until,
                    size_bytes=r[2] or 0,
                )
            )
        return entries
    except (WormDatabaseUnreadableError, TimeoutError):  # a deadline is no damage
        raise
    except (sqlite3.Error, OSError, ValueError, TypeError, ValidationError) as exc:
        raise WormDatabaseUnreadableError(db_path, f"{type(exc).__name__}: {exc}") from exc


def merge_worm_database(incoming: Path, into: Path) -> tuple[int, int, list[str]]:
    """Add the locks of *incoming*, a copy of a WORM database, to the database *into*.

    A lock is only ever added or extended: a row missing in *into* is inserted, the
    later ``locked_until`` wins and every hold id is kept. Stored bytes of a row that
    *into* has are never replaced.

    Returns:
        ``(rows added, rows whose lock grew, ids stored with other bytes in *into*)``.

    Raises:
        WormDatabaseUnreadableError: either database cannot be read as one.
        sqlite3.Error: *into* cannot be written.
    """
    read_worm_entries(incoming)  # both fail closed on damage before anything is written
    read_worm_entries(into)
    refuse_database_in_sealed_capsule(into)
    source = sqlite3.connect(f"file:{quote(str(incoming.resolve()))}?mode=ro", uri=True)
    try:
        columns = {c[1] for c in source.execute(f"PRAGMA table_info({_TABLE})")}
        holds = "hold_ids" if "hold_ids" in columns else "''"
        rows = source.execute(
            f"SELECT capsule_id, data, sha256, locked_until, {holds} FROM {_TABLE}"  # noqa: S608
        ).fetchall()
    finally:
        source.close()
    added = extended = 0
    other_bytes: list[str] = []
    conn = sqlite3.connect(into, timeout=READ_BUSY_TIMEOUT_S, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")  # closing without COMMIT rolls back
        if "hold_ids" not in {c[1] for c in conn.execute(f"PRAGMA table_info({_TABLE})")}:
            conn.execute(f"ALTER TABLE {_TABLE} ADD COLUMN hold_ids TEXT NOT NULL DEFAULT ''")
        for capsule_id, data, sha256, locked_until, hold_ids in rows:
            found = conn.execute(
                f"SELECT sha256, locked_until, hold_ids FROM {_TABLE}"  # noqa: S608
                " WHERE capsule_id = ?",
                (capsule_id,),
            ).fetchone()
            if found is None:
                conn.execute(
                    f"INSERT INTO {_TABLE}"  # noqa: S608
                    " (capsule_id, data, sha256, locked_until, hold_ids) VALUES (?,?,?,?,?)",
                    (capsule_id, data, sha256, locked_until, hold_ids),
                )
                added += 1
                continue
            stored_sha, stored_until, stored_holds = found
            if stored_sha != sha256:
                other_bytes.append(str(capsule_id))
            later = datetime.fromisoformat(locked_until) > datetime.fromisoformat(stored_until)
            union = ",".join(
                dict.fromkeys(h for h in f"{stored_holds},{hold_ids}".split(",") if h)
            )
            if later or union != stored_holds:
                conn.execute(
                    f"UPDATE {_TABLE} SET locked_until = ?, hold_ids = ?"  # noqa: S608
                    " WHERE capsule_id = ?",
                    (locked_until if later else stored_until, union, capsule_id),
                )
                extended += 1
        conn.execute("COMMIT")
    finally:
        conn.close()
    return added, extended, other_bytes


_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS worm_capsules (
    capsule_id TEXT PRIMARY KEY,
    data BLOB NOT NULL,
    sha256 TEXT NOT NULL,
    locked_until TEXT NOT NULL,
    hold_ids TEXT NOT NULL DEFAULT ''
);
"""


class LocalWormAdapter:
    """SQLite append-only WORM adapter. Dev/test only — not true WORM.

    A local filesystem administrator with direct SQLite access can modify
    this file. Do not use for production compliance purposes.
    """

    def __init__(self, db_path: Path) -> None:
        refuse_database_in_sealed_capsule(db_path)
        self._db = db_path
        self._db.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute(_CREATE_SQL)

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db)

    def put(self, capsule_id: str, data: bytes, retention_days: int) -> WormReceipt:
        locked_until = datetime.now(tz=timezone.utc) + timedelta(days=retention_days)
        sha = hashlib.sha256(data).hexdigest()
        with self._conn() as conn:
            # INSERT OR IGNORE preserves the original data if capsule_id already exists
            conn.execute(
                "INSERT OR IGNORE INTO worm_capsules"
                " (capsule_id, data, sha256, locked_until) VALUES (?,?,?,?)",
                (capsule_id, data, sha, locked_until.isoformat()),
            )
            stored, stored_until = conn.execute(
                "SELECT data, locked_until FROM worm_capsules WHERE capsule_id=?",
                (capsule_id,),
            ).fetchone()
        # A receipt states what is stored: other bytes are refused, and a repeated
        # put reports the first lock date, which it did not extend.
        if stored != data:
            raise WormContentConflictError(capsule_id)
        locked_until = datetime.fromisoformat(stored_until)
        return WormReceipt(
            capsule_id=capsule_id,
            backend_type="local",
            locked_until=locked_until,
            backend_confirmation_token=sha[:16],
        )

    def get(self, capsule_id: str) -> bytes:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT data, sha256 FROM worm_capsules WHERE capsule_id=?", (capsule_id,)
            ).fetchone()
        if row is None:
            raise KeyError(capsule_id)
        data = cast(bytes, row[0])
        if hashlib.sha256(data).hexdigest() != row[1]:
            raise WormContentMismatchError(capsule_id)
        return data

    def lock(self, capsule_id: str, hold_id: str) -> None:
        if "," in hold_id:
            raise ValueError(f"hold_id must not contain commas: {hold_id!r}")
        with self._conn() as conn:
            result = conn.execute(
                """UPDATE worm_capsules
                   SET hold_ids = CASE WHEN hold_ids = '' THEN ? ELSE hold_ids || ',' || ? END
                   WHERE capsule_id = ?""",
                (hold_id, hold_id, capsule_id),
            )
            if result.rowcount == 0:
                raise KeyError(capsule_id)

    def list(self, prefix: str | None = None) -> list[WormEntry]:
        with self._conn() as conn:
            if prefix:
                rows = conn.execute(
                    "SELECT capsule_id, locked_until, length(data)"
                    " FROM worm_capsules WHERE capsule_id LIKE ?",
                    (f"{prefix}%",),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT capsule_id, locked_until, length(data) FROM worm_capsules"
                ).fetchall()
        return [
            WormEntry(
                capsule_id=r[0],
                locked_until=datetime.fromisoformat(r[1]),
                size_bytes=r[2],
            )
            for r in rows
        ]

    def verify_integrity(self, capsule_id: str) -> IntegrityResult:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT data, sha256 FROM worm_capsules WHERE capsule_id=?", (capsule_id,)
            ).fetchone()
        if row is None:
            return IntegrityResult(capsule_id=capsule_id, ok=False, error="not found")
        data, stored_sha = cast(bytes, row[0]), row[1]
        actual_sha = hashlib.sha256(data).hexdigest()
        if actual_sha != stored_sha:
            return IntegrityResult(capsule_id=capsule_id, ok=False, error="sha256 mismatch")
        return IntegrityResult(capsule_id=capsule_id, ok=True)
