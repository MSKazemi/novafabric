"""Remove what a redaction took out of a capsule from the stores derived from it.

A capsule's text is copied into ``registry.db`` (content-search index, runs list,
lineage graph) and into the ``nova query`` row cache. Rewriting the capsule leaves
those copies as they were, so a redaction also reads them again and reduces what
is left of the earlier bytes in the database files. It may not remove all of
them: ``nova search --reindex --all`` rebuilds the search index without them.

Every call does all of it, whatever this redaction changed: an earlier call may
have failed part way, and a second ``nova redact`` finds nothing left in the files.
A copy of a capsule never speaks for the run: where another capsule holds the
``run_id``, the copies are read again from that one.

Only the databases this process is pointed at can be reached. A registry named by
``--db-path`` elsewhere catches up at its next ``nova search --reindex``, which
sees that the files changed; a backup keeps what it was made of.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

from novafabric._paths import default_capsule_dir, registry_db_path
from novafabric._sqlite_util import connect_sqlite, refuse_database_in_sealed_capsule
from novafabric.query.cache import cache_db_path, forget_capsule
from novafabric.query.content_index import (
    content_index_enabled,
    fts5_available,
    has_content_index,
    index_capsule,
    mark_unindexed,
    scrub_database,
    truncate_wal,
)
from novafabric.registry.runs_cache import manifest_run_id, rival_holder, upsert_run

logger = logging.getLogger(__name__)


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,)).fetchone()
    return row is not None


def _names_run(capsule_dir: Path, run_id: str) -> bool:
    from novafabric.serve.capsule_loader import load_manifest_for_index  # noqa: PLC0415

    try:
        manifest = load_manifest_for_index(capsule_dir)
        return manifest_run_id(manifest, capsule_dir.name) == run_id
    except Exception:  # noqa: BLE001 - what cannot be read holds no run
        return False


def _other_holder(conn: sqlite3.Connection, capsule_dir: Path, run_id: str) -> Path | None:
    """The capsule that holds *run_id* when *capsule_dir* is a copy of it, else ``None``.

    The runs list decides first. It may not have been filled, so the capsule named
    after the run is also looked for in the default store and beside this one. An
    original kept anywhere else and never listed cannot be found.
    """
    if _has_table(conn, "runs_cache"):
        holder = rival_holder(conn, run_id, capsule_dir)
        if holder is not None:
            return holder
        row = conn.execute(
            "SELECT capsule_path FROM runs_cache WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row and row[0] and Path(row[0]).resolve() == capsule_dir.resolve():
            return None  # listed as the run's capsule: a copy elsewhere does not count
    if run_id in (".", "..") or Path(run_id).name != run_id:  # a name, never a path
        return None
    for store in (default_capsule_dir(), capsule_dir.parent):
        other = store / run_id
        try:
            if other.is_dir() and not other.samefile(capsule_dir) and _names_run(other, run_id):
                return other
        except OSError:
            continue
    return None


def _reindex_search(conn: sqlite3.Connection, source: Path, run_id: str) -> None:
    """Drop the run's search text and, if it was indexed, read it again from *source*."""
    if not has_content_index(conn):
        return
    if conn.execute(
        "SELECT 1 FROM capsule_index_state WHERE run_id = ?1"
        " UNION ALL SELECT 1 FROM capsule_docs WHERE run_id = ?1",
        (run_id,),
    ).fetchone() is None:
        return
    # Marked first, in one transaction with the removal: whatever stops the read
    # below, searches say this run is not in their results.
    mark_unindexed(conn, run_id)
    if not (content_index_enabled() and fts5_available()):
        return
    if not _names_run(source, run_id):
        return  # the folder name a skipped copy is marked under: it stays marked
    try:
        index_capsule(conn, source, run_id)
    except Exception as exc:  # noqa: BLE001 - the old text is gone; only the new is missing
        logger.warning(
            "redaction: run %s left out of the search index (%s);"
            " run `nova search --reindex`",
            run_id,
            type(exc).__name__,
        )


def _refresh_listed_run(conn: sqlite3.Connection, capsule_dir: Path, run_id: str) -> None:
    """Rewrite the runs-list row (it holds the command) from the redacted manifest."""
    from novafabric.serve.capsule_loader import load_manifest_for_index  # noqa: PLC0415
    from novafabric.server.capsule_index import summary_row  # noqa: PLC0415

    if not _has_table(conn, "runs_cache"):
        return
    row = conn.execute(
        "SELECT capsule_path FROM runs_cache WHERE run_id = ?", (run_id,)
    ).fetchone()
    if row is None or not row[0] or Path(row[0]).resolve() != capsule_dir.resolve():
        return
    try:
        manifest = load_manifest_for_index(capsule_dir)
        upsert_run(conn, summary_row(run_id, manifest, str(row[0])))
    except Exception as exc:  # noqa: BLE001 - a row that cannot be rewritten is removed
        logger.warning("redaction: run %s removed from the runs list: %s", run_id, exc)
        conn.execute("DELETE FROM runs_cache WHERE run_id = ?", (run_id,))


def _refresh_lineage(
    conn: sqlite3.Connection, source: Path, run_id: str, registry: Path
) -> None:
    """Replace the run's lineage with what *source* holds, if the graph has the run."""
    from novafabric.lineage._importer import index_capsule_lineage  # noqa: PLC0415
    from novafabric.lineage._store import remove_run_lineage  # noqa: PLC0415

    if not _has_table(conn, "lineage_edges") or conn.execute(
        "SELECT 1 FROM lineage_edges WHERE capsule_run_id = ?", (run_id,)
    ).fetchone() is None:
        return
    try:
        # Old rows go and new ones land in one transaction, so a locked database
        # keeps the run's rows for the next call.
        result = index_capsule_lineage(
            source, db_path=registry, run_id=run_id, rewrite_nodes=True
        )
        # No warning: there is no lineage.jsonl to read again, and the rows stay.
        unread = result.warning if result.skipped else None
    except sqlite3.Error:
        raise  # not the file's fault: the database is reported as not cleared
    except Exception as exc:  # noqa: BLE001 - a file that cannot be imported
        unread = type(exc).__name__
    if unread is not None:
        logger.warning(
            "redaction: lineage of run %s removed, its lineage.jsonl cannot be imported: %s",
            run_id,
            unread,
        )
        remove_run_lineage(conn, run_id)
        conn.commit()


def _purge_registry(path: Path, capsule_dir: Path, run_ids: Sequence[str]) -> None:
    refuse_database_in_sealed_capsule(path)
    with closing(connect_sqlite(path)) as conn:
        conn.execute("PRAGMA secure_delete=ON")
        for run_id in run_ids:
            source = _other_holder(conn, capsule_dir, run_id) or capsule_dir
            _reindex_search(conn, source, run_id)
            _refresh_listed_run(conn, capsule_dir, run_id)
            conn.commit()
            _refresh_lineage(conn, source, run_id, path)
        scrub_database(conn)


def _purge_query_cache(path: Path, capsule_dir: Path) -> None:
    refuse_database_in_sealed_capsule(path)
    with closing(connect_sqlite(path)) as conn:
        conn.execute("PRAGMA secure_delete=ON")
        forget_capsule(conn, capsule_dir)
        conn.commit()
        if not truncate_wal(conn):
            raise sqlite3.OperationalError("write-ahead log still in use by a reader")


def forget_redacted_text(
    capsule_dir: Path, run_id: str, *, registry_path: Path | None = None
) -> list[str]:
    """Clear the derived copies of *capsule_dir* after it was rewritten; never raises.

    Returns the databases that may still hold the earlier text, as paths.
    """
    run_ids = list(dict.fromkeys((run_id, capsule_dir.name)))
    left: list[str] = []
    registry = registry_path or registry_db_path()
    cache = cache_db_path()
    for path, is_registry in ((registry, True), (cache, False)):
        try:
            if not path.is_file():
                continue
            if is_registry:
                _purge_registry(path, capsule_dir, run_ids)
            else:
                _purge_query_cache(path, capsule_dir)
        except Exception as exc:  # noqa: BLE001 - the capsule is redacted: report the copy
            logger.warning(
                "redaction: earlier text may remain in %s: %s: %s",
                path.name,
                type(exc).__name__,
                exc,
            )
            left.append(str(path))
    return left
