"""What a purge must clear besides the capsule: derived rows and their leftovers.

A capsule's run is indexed in three local SQLite files: the registry database
(runs cache, content search, lineage graph), the metadata store and the query
row cache; also in the local knowledge graph and its ingest tracker, if present.
A ``DELETE`` alone leaves the deleted bytes on free pages, in old
full-text index segments and in the write-ahead log, so a sweep that purged
anything also scrubs those files (:func:`scrub`).

Not covered: a PostgreSQL metadata store, non-SQLite lineage backends, free
pages and the write-ahead log of the knowledge graph (KuzuDB), a knowledge graph
kept at a path this process is not configured with, and
blocks the filesystem has already released. A configured PostgreSQL store is
reported by :func:`not_erased`; a lineage backend is chosen in library code, so
it cannot be detected here.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Iterable
from pathlib import Path

from novafabric._paths import metadata_db_path, registry_db_path
from novafabric._sqlite_util import connect_sqlite
from novafabric.kg.isolated import IsolatedKG
from novafabric.lineage._store import remove_run_lineage
from novafabric.metadata_store.sqlite import remove_run_rows
from novafabric.query.cache import cache_db_path, forget_capsule
from novafabric.registry.runs_cache import ensure_runs_cache
from novafabric.server import capsule_index

log = logging.getLogger(__name__)


def not_erased() -> list[str]:
    """Stores this environment is configured to use that a local purge leaves as they are.

    No connection is made: a local purge has no tenant, and the PostgreSQL store
    deletes only inside one.
    """
    if os.environ.get("NOVAFABRIC_METADATA_BACKEND", "").lower() == "postgres":
        return ["postgresql-metadata-store"]
    return []


def _forget_in_knowledge_graph(run_id: str, capsule_path: Path) -> None:
    """Remove the run from the knowledge graph and the graph's ingest tracker.

    Looks where ``nova kg`` and ``nova serve`` put the graph by default, or only
    at ``NOVA_KG_PATH`` when set. Raises when an existing graph cannot be written.
    """
    env = os.environ.get("NOVA_KG_PATH")
    candidates = [Path(env)] if env else [
        capsule_path.parent / ".nova" / "kg" / "nova_kg.kuzu",
        Path(".nova/kg/nova_kg.kuzu"),
    ]
    resolved = str(capsule_path.resolve())
    for kg_path in {p.resolve() for p in candidates}:
        if kg_path.exists():
            # In a worker process: a damaged native store must not end this one.
            # An event-only capsule is identified by its path.
            IsolatedKG().call(kg_path, "forget_run", {"keys": [run_id, resolved]})
        tracker = kg_path.parent / "ingest_tracker.db"
        if tracker.exists():
            conn = connect_sqlite(tracker)
            try:
                conn.execute("PRAGMA secure_delete=ON")
                with conn:
                    conn.execute(
                        "DELETE FROM ingest_state WHERE capsule_path = ?", (resolved,)
                    )
            finally:
                conn.close()


def drop_derived_rows(
    run_id: str, capsule_path: Path, registry_path: Path | None = None
) -> None:
    """Remove the run's rows from every local derived store that exists.

    *registry_path* is the registry database of a server started on another one.

    Raises on any failure, so the caller keeps the capsule and can retry. Nothing
    is committed until every store has taken its delete, so a store that refuses
    leaves the rows in the others too.
    """
    paths = (registry_path or registry_db_path(), metadata_db_path(), cache_db_path())
    opened: dict[Path, sqlite3.Connection] = {}  # one per file, or we block ourselves

    def _existing(path: Path) -> sqlite3.Connection | None:
        """A connection that zeroes what it deletes; None when *path* does not exist."""
        if not path.exists():
            return None
        key = path.resolve()
        if key not in opened:
            opened[key] = connect_sqlite(path)
            opened[key].execute("PRAGMA secure_delete=ON")
        return opened[key]

    try:
        registry, metadata, cache = (_existing(path) for path in paths)
        if registry is not None:
            ensure_runs_cache(registry)
            capsule_index.remove_run(registry, run_id)
            remove_run_lineage(registry, run_id)
        if metadata is not None:
            remove_run_rows(metadata, run_id)
        if cache is not None:
            forget_capsule(cache, capsule_path)
        _forget_in_knowledge_graph(run_id, capsule_path)
        for conn in opened.values():
            conn.commit()
    finally:
        for conn in opened.values():
            conn.close()  # discards whatever was not committed


def drop_index_rows(
    run_ids: Iterable[str], *, registry: Path | None, metadata: Path | None
) -> None:
    """Remove erased runs from index databases that a restore brought back.

    Only the two databases a backup set carries, at the paths given: not the ones
    this process is configured with. Both are scrubbed afterwards. Raises on any
    failure.
    """
    ids = list(run_ids)
    for path, is_registry in ((registry, True), (metadata, False)):
        if path is None or not path.is_file():
            continue
        conn = connect_sqlite(path)
        try:
            conn.execute("PRAGMA secure_delete=ON")
            if is_registry:
                ensure_runs_cache(conn)
            for run_id in ids:
                if is_registry:
                    capsule_index.remove_run(conn, run_id)
                    remove_run_lineage(conn, run_id)
                else:
                    remove_run_rows(conn, run_id)
            conn.commit()
        finally:
            conn.close()
        _scrub_one(path)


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
