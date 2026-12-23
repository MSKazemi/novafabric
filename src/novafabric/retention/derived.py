"""What a purge must clear besides the capsule: derived rows and their leftovers.

A capsule's run is indexed in three local SQLite files: the registry database
(runs cache, content search, lineage graph), the metadata store and the query
row cache. A ``DELETE`` alone leaves the deleted bytes on free pages, in old
full-text index segments and in the write-ahead log, so a sweep that purged
anything also scrubs those files (:func:`scrub`).

Not covered: a PostgreSQL metadata store, non-SQLite lineage backends, and
blocks the filesystem has already released.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from novafabric._paths import metadata_db_path, registry_db_path
from novafabric._sqlite_util import connect_sqlite
from novafabric.lineage._store import remove_run_lineage
from novafabric.metadata_store.sqlite import remove_run_rows
from novafabric.query.cache import cache_db_path, forget_capsule
from novafabric.registry.runs_cache import ensure_runs_cache
from novafabric.server import capsule_index

log = logging.getLogger(__name__)


@contextlib.contextmanager
def _existing(path: Path) -> Iterator[sqlite3.Connection | None]:
    """A connection that zeroes what it deletes; None when *path* does not exist."""
    if not path.exists():
        yield None
        return
    conn = connect_sqlite(path)
    try:
        conn.execute("PRAGMA secure_delete=ON")
        yield conn
        conn.commit()
    finally:
        conn.close()


def drop_derived_rows(run_id: str, capsule_path: Path) -> None:
    """Remove the run's rows from every local derived store that exists.

    Raises on any failure, so the caller keeps the capsule and can retry.
    """
    with _existing(registry_db_path()) as conn:
        if conn is not None:
            ensure_runs_cache(conn)
            capsule_index.remove_run(conn, run_id)
            remove_run_lineage(conn, run_id)
    with _existing(metadata_db_path()) as conn:
        if conn is not None:
            remove_run_rows(conn, run_id)
    with _existing(cache_db_path()) as conn:
        if conn is not None:
            forget_capsule(conn, capsule_path)


def _scrub_one(path: Path) -> None:
    conn = connect_sqlite(path)
    try:
        conn.execute("PRAGMA secure_delete=ON")
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'capsule_fts'"
        ).fetchone():
            # FTS5 only marks a term deleted until its segments are merged.
            conn.execute("INSERT INTO capsule_fts(capsule_fts) VALUES('optimize')")
            conn.commit()
        conn.execute("VACUUM")
        busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        if busy:
            raise sqlite3.OperationalError("write-ahead log still in use by a reader")
    finally:
        conn.close()


def scrub() -> list[str]:
    """Rewrite each derived database so deleted text does not stay in it.

    ``VACUUM`` copies the whole file: the time grows with the database size, it
    needs that much free disk again, and writers wait while it runs. It is
    therefore run once per sweep, not once per capsule. Returns one message per
    database that could not be scrubbed; never raises.
    """
    failures: list[str] = []
    for path in (registry_db_path(), metadata_db_path(), cache_db_path()):
        if not path.exists():
            continue
        try:
            _scrub_one(path)
        except Exception as exc:  # noqa: BLE001 -- the purge already happened
            log.warning("retention: could not scrub %s: %s", path, exc)
            failures.append(f"{path}: {exc}")
    return failures
