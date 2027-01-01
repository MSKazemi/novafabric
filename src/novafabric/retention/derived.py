"""What a purge must clear besides the capsule: derived rows and their leftovers.

A capsule's run is indexed in three local SQLite files: the registry database
(runs cache, content search, lineage graph), the metadata store and the query
row cache; also in the local knowledge graph and its ingest tracker, if present.
The server's replay jobs of the capsule go from the jobs database, with the report
files a job wrote. So do the OTLP log records linked to the run (``runs/<run_id>.jsonl``
in the log store, ADR-0293), unless the manifest names another run than the directory: the
capsule may be a copy. Replay capsules, other replay output, Evidence Bundles, the copy an
export has staged and seal proposals are kept and named: some are signed.
A ``DELETE`` alone leaves the deleted bytes on free pages, in old
full-text index segments and in the write-ahead log, so a sweep that purged
anything also scrubs those files (:func:`scrub`).

A PostgreSQL metadata store and the KuzuDB, PostgreSQL and JanusGraph lineage
stores are purged too when the settings allow it
(:mod:`novafabric.retention.external`).

Not covered: an Apache AGE lineage graph, free pages and the write-ahead
log of the knowledge graph and the lineage file (KuzuDB), graph counts
added without a capsule key (NATS, earlier versions), a knowledge graph
kept at a path this process is not configured with, the NATS JetStream streams,
OpenLineage output, local spool segments, the DuckDB and ClickHouse evidence
stores, OTLP log records filed by trace id or day, or received after the delete,
and blocks the filesystem has already released. :func:`not_erased`
reports the stores this process can tell are configured or present and that the
delete did not clear.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import sqlite3
import time
import uuid
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from novafabric import _bounded_yaml
from novafabric._bounded_yaml import YamlLimitError
from novafabric._capsule_fs import read_capsule_member_or_none
from novafabric._command_line import nova_command
from novafabric._paths import (
    default_replays_dir,
    evidence_dir,
    metadata_db_path,
    nova_home,
    registry_db_path,
    seal_data_dir,
    seal_fallback_data_dirs,
    spool_dir,
)
from novafabric._sqlite_util import connect_sqlite
from novafabric._staging import EXPORT_STAGING
from novafabric.jobs.store import default_jobs_db_path, remove_replay_jobs
from novafabric.kg.capsule_ingest import manifest_run_id, recorded_run_id
from novafabric.kg.isolated import IsolatedKG, KGBusyError
from novafabric.lineage._store import remove_run_lineage
from novafabric.metadata_store.sqlite import remove_run_rows
from novafabric.otel.logs_ingest import ENV_LOG_DIR, default_log_store_dir, run_log_path
from novafabric.query.cache import cache_db_path, forget_capsule
from novafabric.query.content_index import scrub_database
from novafabric.registry.runs_cache import ensure_runs_cache
from novafabric.retention.external import (
    JANUSGRAPH_LINEAGE,
    KUZU_LINEAGE,
    POSTGRES_LINEAGE,
    POSTGRES_METADATA,
    ExternalStores,
    janusgraph_url,
    kuzu_lineage_paths,
    postgres_lineage_dsns,
    postgres_registry_selected,
)
from novafabric.retention.holds import unresolved_link_on_path
from novafabric.retention.models import SweepItem
from novafabric.retention.sweep import scan_capsules
from novafabric.server import capsule_index

log = logging.getLogger(__name__)

#: What :func:`not_erased` calls the OTLP log records linked to a run.
OTLP_LOG_STORE = "otlp-logs"

#: A reader (a status or topology query) holds the graph for a moment: wait for it.
_GRAPH_BUSY_ATTEMPTS = 10
_GRAPH_BUSY_PAUSE_S = 0.5

#: A run id that any YAML spelling without a backslash shows literally ...
_LITERAL_RUN_ID = re.compile(r"[A-Za-z0-9._:-]+")
#: ... unless it can be ``str()`` of a number, date or boolean (``1_000`` is "1000").
_MAY_BE_A_SCALAR = re.compile(r"[-+]?[0-9][0-9.:+-]*(e[-+]?[0-9]+)?|True|False|-?inf|nan")
#: A whole top-level ``run_id`` line of a manifest that does not parse. One cut off at
#: the end of the file, or continued on the next line, does not match.
_RUN_ID_LINE = re.compile(r"^run_id:[ \t][^\r\n]*\r?\n(?![ \t])", re.MULTILINE)
#: The run a ``replay_result.yaml`` is a replay of.
_REPLAY_OF_LINE = re.compile(r"^replay_of_run_id:[ \t]+['\"]?([^'\"\r\n]+)", re.MULTILINE)
#: The files of a replay output that is not a replay capsule.
_REPORT_FILES = {"replay_result.yaml", "dry_run_report.txt"}

#: Where the registry and the metadata database keep a run id.
_REGISTRY_RUN_IDS = (
    ("lineage_edges", "capsule_run_id"),
    ("lineage_nodes", "first_seen_capsule_run_id"),
    ("runs_cache", "run_id"),
)
#: Where the content-search index, also in the registry database, keeps a run id.
_SEARCH_RUN_IDS = (("capsule_docs", "run_id"), ("capsule_index_state", "run_id"))
_METADATA_RUN_IDS = (("runs", "run_id"), ("capsules", "run_id"), ("signatures", "run_id"))


@dataclass(frozen=True)
class GraphEntry:
    """What the knowledge graph knows a capsule by. Read while the capsule is in place."""

    #: Where the capsule is before the delete; its parent is the capsule store.
    capsule_path: Path
    #: The key of an event-only capsule, and of this directory in the ingest tracker.
    resolved: str
    #: ``str()`` of the manifest ``run_id``; the directory name when there is none.
    run_id: str
    #: False when the manifest does not say which run it has, so *run_id* is only the
    #: directory name and rows may be stored under another id.
    run_id_known: bool = True
    #: The capsule as a binding matches it, for a purge that runs after it is gone;
    #: None when it could not be read.
    facts: SweepItem | None = field(default=None, compare=False)


def _states_run_id(capsule_path: Path, run_id: str) -> bool:
    """Whether the manifest of *capsule_path* parses and gives *run_id*.

    A damaged one does not count, even if its text shows an id: that text is not
    enough to delete rows by, nor to call the erasure complete.
    """
    for name in ("capsule.yaml", "capsule.json"):  # the second is the older name
        manifest = capsule_path / name
        if not os.path.lexists(manifest):
            continue
        try:
            text = read_capsule_member_or_none(manifest, operation="capsule delete")
        except OSError:
            return False
        # U+FFFD stands for bytes that could not be decoded.
        return "\ufffd" not in run_id and manifest_run_id(_parsed(text or "")) == run_id
    return False


def graph_entry(capsule_path: Path) -> GraphEntry:
    """The :class:`GraphEntry` of *capsule_path*.

    Call it before the capsule is moved or removed: the graph is keyed by the
    manifest ``run_id``, which a renamed or copied directory does not show.
    """
    resolved = str(capsule_path.resolve())
    try:
        run_id = recorded_run_id(capsule_path)
    except YamlLimitError:  # ingest refuses such a manifest too
        run_id = None
    run_id = run_id or capsule_path.name
    return GraphEntry(
        capsule_path,
        resolved,
        run_id,
        _states_run_id(capsule_path, run_id),
        _matched_item(capsule_path),
    )


def _matched_item(capsule_path: Path) -> SweepItem | None:
    """The capsule at *capsule_path* as a sweep reads it, or None."""
    try:
        found = scan_capsules(capsule_path.parent, only=[capsule_path.name])
    except Exception as exc:  # noqa: BLE001 — unknown: a binding hold then keeps the rows
        log.warning("capsule %s cannot be read (%s)", capsule_path.name, type(exc).__name__)
        return None
    return None if found.unreadable or not found.items else found.items[0]


def _spool_holds_events(directory: Path) -> bool:
    """Whether *directory* holds spool segments: committed, staged or set aside."""
    try:
        with os.scandir(directory) as entries:
            return any(
                e.name.endswith((".jsonl", ".jsonl.staged", ".jsonl.tmp", ".unreadable"))
                for e in entries
            )
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True  # it is there and cannot be listed: do not call it empty


def _duckdb_holds_rows(path: Path) -> bool:
    """Whether the DuckDB file at *path* has a row in any table.

    The file alone says nothing: a cost report creates it, with empty tables, to
    read from it. One that cannot be read counts as holding rows.
    """
    if not path.exists():
        return False
    try:
        import duckdb  # noqa: PLC0415 — an optional extra

        conn = duckdb.connect(str(path), read_only=True)
        try:
            tables = conn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main' AND table_type = 'BASE TABLE'"
            ).fetchall()
            for (table,) in tables:
                quoted = str(table).replace('"', '""')
                if conn.execute(f'SELECT 1 FROM "{quoted}" LIMIT 1').fetchone():
                    return True
            return False
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 — unknown content is not "empty"
        log.debug("could not read %s: %s", path, type(exc).__name__)
        return True


def _copy_stores() -> list[str]:
    """Stores that keep a copy of run events beside the capsule and its index."""
    env = os.environ

    def _set(*names: str) -> bool:
        return any(env.get(name, "").strip() for name in names)

    left: list[str] = []
    if _set("NOVA_NATS_URL", "NOVA_NATS_STREAM", "NOVAFABRIC_SPOOL_STREAM"):
        left.append("nats-jetstream")
    if _set("OPENLINEAGE_FILE"):
        left.append("openlineage-file")
    if _set("OPENLINEAGE_URL"):
        left.append("openlineage-endpoint")
    if _spool_holds_events(spool_dir()):
        left.append("local-spool")
    if _set("NOVA_EVIDENCE_DUCKDB_PATH") or _duckdb_holds_rows(nova_home() / "evidence.duckdb"):
        left.append("duckdb-evidence-store")
    if _set("NOVA_CLICKHOUSE_URL"):
        left.append("clickhouse-evidence-store")
    return left


def _postgres_metadata() -> bool:
    return os.environ.get("NOVAFABRIC_METADATA_BACKEND", "").lower() == "postgres"


def not_erased(
    *,
    metadata_rows_removed: int = 0,
    kept: Iterable[str] = (),
    cleared: Iterable[str] = (),
) -> list[str]:
    """Stores that may still hold the run after a local purge.

    *metadata_rows_removed* is what the delete itself removed from the metadata
    store (a server delete with a tenant): a PostgreSQL store it did delete from
    is then not named. *kept* names the local stores in which the delete kept rows
    (the ``left`` of :func:`drop_derived_rows`) and what :meth:`ExternalStores.found`
    tells; they come first. *cleared* names
    the stores the delete did clear (:meth:`ExternalStores.cleared`): left out.

    Read from the settings and the files on this host; no connection is made, so
    a named store *may* hold rows of the run. An empty list is not proof of
    erasure: a store used only by library code, through ``--kuzu-path`` or by
    another host's settings cannot be seen from here.
    """
    env = os.environ
    left: list[str] = list(dict.fromkeys(kept))
    done = set(cleared)
    if (
        _postgres_metadata()
        and not metadata_rows_removed
        and POSTGRES_METADATA not in done
        and POSTGRES_METADATA not in left
    ):
        left.append(POSTGRES_METADATA)
    # The Postgres registry (a server's, or a `nova migrate-to-postgres` copy)
    # holds the lineage tables. A DSN alone counts: the copy outlives the setting.
    postgres = postgres_registry_selected() or postgres_lineage_dsns()
    if postgres and POSTGRES_LINEAGE not in done and POSTGRES_LINEAGE not in left:
        left.append(POSTGRES_LINEAGE)
    # The NOVA_LINEAGE_* settings are not read by NovaFabric, but the deployment
    # profiles set them: a deployment that has them may have filled that backend.
    lineage = env.get("NOVA_LINEAGE_BACKEND", "").strip().lower()
    # A named file that is not on this host still counts: it may be on another one.
    named = env.get("NOVA_KUZU_PATH") or env.get("NOVA_KUZU_DB_PATH")
    kuzu = named or kuzu_lineage_paths()[0].exists()
    if (kuzu or lineage == "kuzudb") and KUZU_LINEAGE not in done:
        left.append(KUZU_LINEAGE)
    if (lineage == "janusgraph" or janusgraph_url()) and JANUSGRAPH_LINEAGE not in done:
        left.append(JANUSGRAPH_LINEAGE)
    if lineage not in ("", "sqlite", "kuzudb", "janusgraph"):
        left.append("non-sqlite-lineage")
    # As for the lineage file: a graph that a setting names and that is not here was
    # not purged, and may be on another host.
    graph = env.get("NOVA_KG_PATH")
    if graph and not os.path.exists(graph) and "knowledge-graph" not in left:
        left.append("knowledge-graph")
    # And for the log store: named and not here, or behind a link that leads nowhere.
    logs = env.get(ENV_LOG_DIR, "").strip()
    unreachable = unresolved_link_on_path(default_log_store_dir() / "runs") is not None
    if (unreachable or (logs and not os.path.exists(logs))) and OTLP_LOG_STORE not in left:
        left.append(OTLP_LOG_STORE)
    return left + _copy_stores()


def _parsed(text: str) -> object:
    """*text* as YAML, or None when it does not parse."""
    try:
        return _bounded_yaml.safe_load(text)
    except (YamlLimitError, ValueError, RecursionError, yaml.YAMLError):
        return None


def _stated_run_ids(text: str) -> set[str]:
    """The ``run_id`` a manifest that does not parse still states; empty if unclear."""
    stated = {manifest_run_id(_parsed(line)) for line in _RUN_ID_LINE.findall(text)}
    return set() if None in stated else {i for i in stated if i}


def _ids_shown(path: Path, text: str, wanted: frozenset[str]) -> tuple[set[str], bool]:
    """The run ids of the capsule at *path*, whose manifest is *text*.

    The flag is False when the manifest does not say, and these are the *wanted*
    ids it may have.
    """
    manifest = _parsed(text)
    if isinstance(manifest, dict):
        return {manifest_run_id(manifest) or path.name}, True
    stated = _stated_run_ids(text)
    if stated:
        return stated, True
    # Damaged: keep the data. Its directory name, and any wanted id it still shows.
    # An escape can spell an id that the text does not show.
    return {path.name} | {i for i in wanted if i in text or "\\" in text}, False


class RunIdDirs:
    """Which capsules of the entries' stores have their run ids, read once for a batch.

    Every manifest of a store is read, so a batch of purges shares one of these.
    A directory that has gone since no longer counts; a capsule added since is
    not seen. A manifest that exists but cannot be read may hold any run id, so
    all of them count as kept while it is there. :meth:`in_doubt` tells the ids
    that are kept for such a reason only.

    Raises ``OSError`` when a store cannot be listed, so nothing is removed on a
    guess.
    """

    def __init__(self, entries: Sequence[GraphEntry]) -> None:
        self._stores = frozenset(e.capsule_path.parent for e in entries)
        self._wanted = frozenset(e.run_id for e in entries) | frozenset(
            e.capsule_path.name for e in entries
        )
        self._dirs: dict[str, set[str]] = {}  # run id -> resolved capsule directories
        self._maybe: dict[str, set[str]] = {}  # the same, where the manifest does not say
        self._unreadable: set[str] = set()
        self._replays: dict[Path, str] | None = None  # replay output -> the run it replayed
        # Lets most manifests be skipped unparsed.
        literal = all(
            _LITERAL_RUN_ID.fullmatch(i) and not _MAY_BE_A_SCALAR.fullmatch(i)
            for i in self._wanted
        )
        for store in self._stores:
            with os.scandir(store) as children:
                for child in children:
                    if child.is_dir():
                        self._read(Path(child.path), literal)

    def _read(self, path: Path, literal: bool) -> None:
        manifest = path / "capsule.yaml"
        text = read_capsule_member_or_none(manifest, operation="capsule delete")
        if text is None:
            try:
                os.lstat(manifest)
            except (FileNotFoundError, NotADirectoryError):
                return  # not a capsule
            except OSError:
                pass
            try:
                os.stat(manifest)
            except FileNotFoundError:
                # A link to nothing: no manifest either, only the directory's name.
                self._maybe.setdefault(path.name, set()).add(str(path.resolve()))
                return
            except OSError:
                pass
            log.warning(
                "capsule %s: manifest cannot be read, so purges keep the rows of "
                "the run ids they would remove",
                path.name,
            )
            self._unreadable.add(str(path.resolve()))
            return
        if (
            literal
            and path.name not in self._wanted
            and "\\" not in text
            and not any(i in text for i in self._wanted)
        ):
            return
        run_ids, certain = _ids_shown(path, text, self._wanted)
        found = self._dirs if certain else self._maybe
        for run_id in run_ids:
            found.setdefault(run_id, set()).add(str(path.resolve()))

    def has_replay_output(self, run_ids: set[str]) -> bool:
        """Whether a replay of one of *run_ids* is in a store or the replays directory."""
        if self._replays is None:
            self._replays = {}
            for root in {*self._stores, default_replays_dir()}:
                for result in root.glob("*/replay_result.yaml"):
                    text = read_capsule_member_or_none(result, operation="capsule delete")
                    found = _REPLAY_OF_LINE.search(text or "")
                    if found:
                        self._replays[result.parent] = found.group(1).strip()
        return any(i in run_ids and d.is_dir() for d, i in self._replays.items())

    def covers(self, entries: Sequence[GraphEntry]) -> bool:
        """Whether this was read for every store and run id of *entries*."""
        return all(
            e.capsule_path.parent in self._stores and e.run_id in self._wanted
            for e in entries
        )

    def kept(self, entries: Sequence[GraphEntry]) -> set[str]:
        """Run ids of *entries* that a capsule staying in the store also has."""
        leaving = {e.resolved for e in entries}
        wanted = {e.run_id for e in entries}
        certain = {i for i in wanted if self._staying(self._dirs.get(i, ()), leaving)}
        return certain | set(self.in_doubt(entries))

    def in_doubt(self, entries: Sequence[GraphEntry]) -> dict[str, list[str]]:
        """The kept run ids that no staying capsule is known to have.

        Each with the names of the directories whose manifest does not say.
        """
        leaving = {e.resolved for e in entries}
        unreadable = self._staying(self._unreadable, leaving)
        doubt: dict[str, list[str]] = {}
        for run_id in {e.run_id for e in entries}:
            maybe = unreadable + self._staying(self._maybe.get(run_id, ()), leaving)
            if maybe and not self._staying(self._dirs.get(run_id, ()), leaving):
                doubt[run_id] = sorted(Path(d).name for d in maybe)
        return doubt

    @staticmethod
    def _staying(dirs: Iterable[str], leaving: set[str]) -> list[str]:
        return [d for d in dirs if d not in leaving and os.path.isdir(d)]


def _read_for(entries: Sequence[GraphEntry], known: RunIdDirs | None) -> RunIdDirs:
    """*known* when it was read for *entries*, else a fresh read."""
    return known if known is not None and known.covers(entries) else RunIdDirs(entries)


def run_id_stays(capsule_path: Path, run_id: str, known: RunIdDirs | None = None) -> bool:
    """Whether a capsule other than the one at *capsule_path* has *run_id* in its store.

    *capsule_path* need not exist any more: a delete has moved it aside.
    """
    entry = GraphEntry(capsule_path, str(capsule_path.resolve()), run_id)
    return run_id in _read_for([entry], known).kept([entry])


def _forget_keys(kg_path: Path, keys: list[str]) -> None:
    """One knowledge-graph worker call, waiting a little for a busy store."""
    for attempt in range(1, _GRAPH_BUSY_ATTEMPTS + 1):
        try:
            # In a worker process: a damaged native store must not end this one.
            IsolatedKG().call(kg_path, "forget_run", {"keys": keys})
            return
        except KGBusyError:
            if attempt == _GRAPH_BUSY_ATTEMPTS:
                raise
            time.sleep(_GRAPH_BUSY_PAUSE_S)


def _by_graph(entries: Sequence[GraphEntry]) -> dict[Path, list[GraphEntry]]:
    """*entries* by the graph files that may hold them, existing or not.

    Looks where ``nova kg`` and ``nova serve`` put the graph by default, or only
    at ``NOVA_KG_PATH`` when set.
    """
    env = os.environ.get("NOVA_KG_PATH")
    graphs: dict[Path, list[GraphEntry]] = {}
    for entry in entries:
        candidates = [Path(env)] if env else [
            entry.capsule_path.parent / ".nova" / "kg" / "nova_kg.kuzu",
            Path(".nova/kg/nova_kg.kuzu"),
        ]
        for kg_path in {p.resolve() for p in candidates}:
            graphs.setdefault(kg_path, []).append(entry)
    return graphs


def forget_in_knowledge_graph(
    entries: Sequence[GraphEntry], known: RunIdDirs | None = None
) -> None:
    """Remove the capsules' runs from the knowledge graph.

    Each graph takes one worker call, however many *entries* there are. A run id
    that another capsule in the same store also has stays in the graph. Raises
    when an existing graph cannot be written. *known* saves reading the manifests.
    """
    for kg_path, mine in _by_graph(entries).items():
        if kg_path.exists():
            kept = _read_for(mine, known).kept(mine)
            keys = {e.resolved for e in mine} | ({e.run_id for e in mine} - kept)
            _forget_keys(kg_path, sorted(keys))


def set_ingest_tracked(entries: Sequence[GraphEntry], tracked: bool) -> None:
    """Mark the capsules in the graphs' ingest trackers, or remove their rows.

    A marked capsule is left alone by ``nova serve``'s auto-ingest. Only a
    tracker that already exists is written. The record of a capsule that the graph left
    out goes too: it names the run.
    """
    for kg_path, mine in _by_graph(entries).items():
        tracker = kg_path.parent / "ingest_tracker.db"
        if not tracker.exists():
            continue
        conn = connect_sqlite(tracker)
        try:
            conn.execute("PRAGMA secure_delete=ON")
            with conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO ingest_state (capsule_path, ingested_at) "
                    "VALUES (?, datetime('now'))"
                    if tracked
                    else "DELETE FROM ingest_state WHERE capsule_path = ?",
                    [(e.resolved,) for e in mine],
                )
                # A tracker of an earlier release has no such table.
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name = 'left_out'"
                ).fetchone():
                    conn.executemany(
                        "DELETE FROM left_out WHERE capsule_path = ?",
                        [(e.resolved,) for e in mine],
                    )
        finally:
            conn.close()


def _listed_elsewhere(conn: sqlite3.Connection, run_id: str, entry: GraphEntry) -> bool:
    """Whether the runs-cache row of *run_id* shows a capsule other than *entry*'s."""
    row = conn.execute(
        "SELECT capsule_path FROM runs_cache WHERE run_id = ?", (run_id,)
    ).fetchone()
    return bool(row and row[0]) and str(Path(row[0]).resolve()) != entry.resolved


def _holds_rows(
    conn: sqlite3.Connection,
    columns: Iterable[tuple[str, str]],
    run_ids: Iterable[str] | None = None,
) -> bool:
    """Whether a (table, run-id column) of *columns* that exists has a row.

    A row of one of *run_ids*, or of any run when that is None.
    """
    present = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    wanted = None if run_ids is None else list(run_ids)
    return any(
        conn.execute(
            f"SELECT 1 FROM {table} WHERE {column} "  # noqa: S608
            + ("IS NOT NULL LIMIT 1" if i is None else "= ? LIMIT 1"),
            () if i is None else (i,),
        ).fetchone()
        for table, column in columns
        if table in present
        for i in ([None] if wanted is None else wanted)
    )


def _search_index_keeps(
    conn: sqlite3.Connection, doubt: Iterable[str], unsure: bool
) -> bool:
    """Whether indexed text of a run that was to be removed may be left.

    Call it after the removal: what is left of a *doubt* id was kept, and when the
    capsule's own run id is *unsure* any indexed run may be it.
    """
    if unsure and _holds_rows(conn, _SEARCH_RUN_IDS):
        return True
    return _holds_rows(conn, _SEARCH_RUN_IDS, doubt)


def _would_remove(
    conn: sqlite3.Connection,
    remove: Callable[[sqlite3.Connection, str], None],
    run_ids: Iterable[str],
) -> bool:
    """Whether *remove* finds rows of any of *run_ids*. Changes nothing."""
    conn.execute("SAVEPOINT would_remove")
    # Counted after it: FTS5 writes its pending deletes when a savepoint opens.
    before = conn.total_changes
    try:
        for run_id in run_ids:
            remove(conn, run_id)
        return conn.total_changes > before
    finally:
        conn.execute("ROLLBACK TO would_remove")
        conn.execute("RELEASE would_remove")


def _remove_replay_report(store: Path, replay_id: object) -> None:
    """Remove the report a replay job wrote into *store*.

    Only a directory that holds nothing else: a replay capsule may be sealed.
    """
    if not isinstance(replay_id, str) or Path(replay_id).name != replay_id or replay_id == "..":
        return
    out = store / replay_id
    if out.is_symlink() or not out.is_dir():
        return
    names = set(os.listdir(out))
    if names and names <= _REPORT_FILES:
        shutil.rmtree(out)


def _in_evidence_bundle(run_ids: set[str]) -> bool:
    """Whether an Evidence Bundle in an evidence directory holds one of *run_ids*.

    A run's own bundle is named after it; a cart's names its runs inside.
    """
    for folder in {evidence_dir(), nova_home() / "evidence"}:
        if any(os.path.lexists(folder / f"{i}.zip") for i in run_ids):
            return True
        if any(_cart_holds(cart, run_ids) for cart in folder.glob("cart-*.zip")):
            return True
    return False


def _cart_holds(cart: Path, run_ids: set[str]) -> bool:
    """Whether a cart bundle holds one of *run_ids*, or cannot be read and may."""
    prefixes = tuple(f"run-capsule/{i}/" for i in run_ids)
    try:
        if not cart.is_file():
            return False
        with zipfile.ZipFile(cart) as bundle:
            return any(n.startswith(prefixes) for n in bundle.namelist())
    except (OSError, zipfile.BadZipFile):
        return True


def _in_export_staging(run_ids: set[str]) -> bool:
    """Whether the staging folder of an evidence directory may hold one of *run_ids*.

    A running export works there, and a killed one leaves its copy there until the next
    export. A copy that does not say which run it is counts: it may be this one.
    """
    for folder in {evidence_dir(), nova_home() / "evidence"}:
        area = folder / EXPORT_STAGING
        try:
            if not os.path.lexists(area):
                continue
            if area.is_symlink() or any(
                _staged_run(work, run_ids) for work in area.iterdir() if work.is_dir()
            ):
                return True
        except OSError:
            return True
    return False


def _staged_run(work: Path, run_ids: set[str]) -> bool:
    """Whether the staging directory *work* of one export may hold one of *run_ids*."""
    if any(_cart_holds(cart, run_ids) for cart in work.glob("cart-*.zip")):
        return True
    for root in work.glob("*/bundle/run-capsule"):
        # One capsule, or a directory for each run of a set.
        copies = [root] if (root / "capsule.yaml").exists() else list(root.iterdir())
        for copy in copies:
            run_id = recorded_run_id(copy) if copy.is_dir() else None
            if run_id is None or run_id in run_ids or copy.name in run_ids:
                return True
    return False


def _kept_records(run_ids: Iterable[str], known: RunIdDirs) -> list[str]:
    """What is kept of a deleted run outside the indexes: named, never removed."""
    ids = {i for i in run_ids if Path(i).name == i and i != ".."}
    base = seal_data_dir()
    left: list[str] = []
    if known.has_replay_output(ids):
        left.append("replay-outputs")
    if _in_evidence_bundle(ids):
        left.append("evidence-bundles")
    if _in_export_staging(ids):
        left.append("evidence-export-staging")
    bases = (base, *seal_fallback_data_dirs(base))
    if any(os.path.lexists(b / "promote" / i) for b in bases for i in ids):
        left.append("seal-proposals")
    return left


def _has_run_logs(log_store: Path) -> bool:
    """False when *log_store* has never filed a record under a run."""
    try:
        os.stat(log_store / "runs")
    except (FileNotFoundError, NotADirectoryError):
        return False
    except PermissionError:
        pass  # it cannot be looked into, which is not "no records"
    return True


def _any_run_log(log_store: Path) -> bool:
    """True when some run has records, or when that cannot be seen."""
    try:
        return any(name.endswith(".jsonl") for name in os.listdir(log_store / "runs"))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except PermissionError:
        return True


def _drop_run_logs(
    log_store: Path,
    ids: list[str],
    kept: set[str],
    doubt: dict[str, list[str]],
    unsure: bool,
) -> str:
    """Remove the log files of *ids*; say why records may remain, else ``""``.

    Raises:
        OSError: a file that is there cannot be removed.
    """
    # A manifest that names another run than its directory may be a copy, and the
    # capsule of that run may be in a store that cannot be searched from here.
    mismatch = len(ids) > 1
    hidden = named = unclear = False
    for i in ids:
        log_file = run_log_path(log_store, i)
        if log_file is None:
            continue
        try:
            os.lstat(log_file)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except PermissionError:
            hidden = True
            continue
        if mismatch:
            named = True
        elif i not in kept:
            log_file.unlink(missing_ok=True)
        elif i in doubt:
            unclear = True
    if hidden:
        return "this user cannot look into the log store"
    if named:
        return "the manifest names another run than the directory"
    if unclear or (unsure and _any_run_log(log_store)):
        return "a manifest does not say which run it has"
    return ""


def drop_derived_rows(
    run_id: str,
    capsule_path: Path,
    registry_path: Path | None = None,
    *,
    graph: GraphEntry,
    in_graph: bool = True,
    known: RunIdDirs | None = None,
    left: list[str] | None = None,
    external: ExternalStores | None = None,
) -> None:
    """Remove the run's rows from every local derived store that exists.

    The capsule's replay jobs go too, and the OTLP log records linked to the run.
    *left* also gets the names of the records of the run that are kept (replay output,
    Evidence Bundles, seal proposals).

    *registry_path* is the registry database of a server started on another one.
    *graph* is :func:`graph_entry` of the capsule, read before it was moved: the
    rows are found by its manifest ``run_id``, and by *run_id* and the directory
    name, which some indexers use. *in_graph* is False when the caller has already
    removed it from the knowledge graph. *known* is the batch's :class:`RunIdDirs`.

    Lineage and metadata rows of an id that another capsule in the same store has
    stay. So does its runs-cache and content-search entry, unless it shows the
    purged capsule: the next index scan then lists the one that stays.

    Rows also stay when the manifest of another capsule does not say which run it
    has. The stores where that kept something are appended to *left*, for
    :func:`not_erased`: the erasure is then incomplete. For the knowledge graph,
    which is not searched, that means it *may* hold the run.

    The same goes for the capsule's own manifest (``graph.run_id_known``): only the
    rows of *run_id* and the directory name go then, and each store that still has
    rows of any run is named, because they may be this one's.

    *external* is the pass's :class:`ExternalStores`. The run is only queued there,
    after the local commit: the caller purges it with ``external.purge`` once nothing
    can restore the capsule, and ``external.cleared(run_id)`` then tells
    :func:`not_erased` which of them no longer hold the run. It is not queued, so
    these stores keep its rows and are named, when another capsule in the store has or
    may have the run id, or when the manifest names another run than the directory:
    that run may be a capsule kept elsewhere.

    The caller scrubs the databases once for all its runs (:func:`scrub`, or a
    server's background scrub). Deleted text can stay in them, above all until
    then, while :func:`scrub_pending` is true.

    Raises on any other failure, so the caller keeps the capsule and can retry. The
    graph is purged first, before any database is write-locked, because that call
    can wait many seconds. No SQLite delete is committed until every database has
    taken its own, so one that refuses leaves the rows in the others too; the
    graph has lost the run by then, and ingest adds the kept capsule again.

    A log file cannot be put back, so it is removed last, before the commits. One
    that cannot be removed raises. None is removed when the manifest names another
    run than the directory, because only this capsule store can be searched for the
    run's own capsule; ``otlp-logs`` is named instead. A copy that kept its run id
    as directory name, in another store that shares the log store, is not seen.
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
        ids: list[str] = []
        kept: set[str] = set()
        doubt: dict[str, list[str]] = {}
        remains: list[str] = []
        unsure = not graph.run_id_known
        has_graph = any(path.exists() for path in _by_graph([graph]))
        has_external = external is not None and external.present()
        log_store = default_log_store_dir()
        has_logs = _has_run_logs(log_store)
        if registry is not None or metadata is not None or has_graph or has_external or has_logs:
            ids = sorted({run_id, graph.run_id, graph.capsule_path.name})
            # Before the first delete: an unlistable store removes nothing.
            entries = [replace(graph, run_id=i) for i in ids]
            known = _read_for(entries, known)
            kept, doubt = known.kept(entries), known.in_doubt(entries)
        if in_graph:
            forget_in_knowledge_graph([graph], known)
            set_ingest_tracked([graph], False)
        if has_graph and (graph.run_id in doubt or unsure):
            remains.append("knowledge-graph")
        if registry is not None:
            ensure_runs_cache(registry)  # commits, so before any delete: the jobs may be here too
        jobs = _existing(default_jobs_db_path())
        running = False
        if jobs is not None:
            # Before any commit: a report that cannot be removed keeps the job rows.
            for state, replay_id in remove_replay_jobs(jobs, graph.resolved):
                _remove_replay_report(graph.capsule_path.parent, replay_id)
                running = running or state == "running"  # it may still write its output
        if registry is not None:
            for i in ids:
                if i not in kept or not _listed_elsewhere(registry, i, graph):
                    capsule_index.remove_run(registry, i)
                if i not in kept:
                    remove_run_lineage(registry, i)
            if _would_remove(registry, remove_run_lineage, doubt) or (
                unsure and _holds_rows(registry, _REGISTRY_RUN_IDS)
            ):
                remains.append("local-lineage")
            if _search_index_keeps(registry, doubt, unsure):
                remains.append("local-search-index")
        if metadata is not None:
            for i in ids:
                if i not in kept:
                    remove_run_rows(metadata, i)
            if _would_remove(metadata, remove_run_rows, doubt) or (
                unsure and _holds_rows(metadata, _METADATA_RUN_IDS)
            ):
                remains.append("local-metadata-store")
        if unsure and _postgres_metadata():
            remains.append(POSTGRES_METADATA)  # rows it removed may not be all
        if cache is not None:
            forget_capsule(cache, capsule_path)
        records: list[str] = []
        if left is not None:  # before any commit: a store that cannot be listed removes nothing
            known = _read_for([graph], known)
            records = _kept_records({run_id, graph.run_id, graph.capsule_path.name}, known)
            if running and "replay-outputs" not in records:
                records.insert(0, "replay-outputs")
        if has_logs and (why := _drop_run_logs(log_store, ids, kept, doubt, unsure)):
            records.append(OTLP_LOG_STORE)
            log.warning(
                "capsule %s: log records of its run may be kept in %s, because %s",
                graph.capsule_path.name,
                OTLP_LOG_STORE,
                why,
            )
        if opened:
            _note_scrub_pending()  # before the commits: it outlives a kill
        for conn in opened.values():
            conn.commit()
        if opened:
            _note_scrub_pending()  # again: a scrub that ran meanwhile saw the rows
        if remains:
            unclear = {name for names in doubt.values() for name in names}
            if unsure:
                unclear.add(graph.capsule_path.name)
            log.warning(
                "capsule %s: rows of its run may be kept in %s, because the manifest of %s "
                "does not say which run it has",
                graph.capsule_path.name,
                ", ".join(remains),
                ", ".join(sorted(unclear)[:5]),
            )
        if left is not None:
            left.extend(remains + records)
            # A server delete removes the folder name's metadata rows only.
            named = {run_id, graph.run_id, graph.capsule_path.name}
            if len(named) > 1 and not unsure and _postgres_metadata():
                left.append(POSTGRES_METADATA)
        # Beside the metadata store every id is looked up, also when nothing is queued.
        if external is not None and has_external:
            external.look_up(run_id, ids)
        # One id only: the directory name, which the manifest does not contradict.
        if external is not None and has_external and not kept and len(ids) == 1:
            external.add(run_id, graph.capsule_path, run_id_known=not unsure, facts=graph.facts)
    finally:
        for conn in opened.values():
            conn.close()  # discards whatever was not committed


def drop_index_rows(
    run_ids: Iterable[str],
    *,
    registry: Path | None,
    metadata: Path | None,
    stores: Iterable[Path] = (),
) -> tuple[list[str], list[str]]:
    """Remove erased runs from index databases that a restore brought back.

    Only the two databases a backup set carries, at the paths given: not the ones
    this process is configured with. Both are scrubbed afterwards. Raises on any
    failure.

    As in :func:`drop_derived_rows`, the rows of an id that another capsule in one
    of the capsule *stores* has stay. Returns the names of the databases that kept
    rows only because a manifest does not say which run it has, and the names of
    those capsules.
    """
    ids = list(run_ids)
    entries = [
        GraphEntry(store / i, str((store / i).resolve()), i)
        for store in stores
        if store.is_dir()
        for i in ids
        # A capsule folder has a plain name. Another id, as a damaged record can hold,
        # would make an unrelated directory the "store" and fail every id's removal.
        if Path(i).name == i and i != ".." and "\0" not in i
    ]
    known = RunIdDirs(entries)
    kept, doubt = known.kept(entries), known.in_doubt(entries)
    remains: list[str] = []
    for path, is_registry in ((registry, True), (metadata, False)):
        if path is None or not path.is_file():
            continue
        remove = remove_run_lineage if is_registry else remove_run_rows
        conn = connect_sqlite(path)
        try:
            conn.execute("PRAGMA secure_delete=ON")
            if is_registry:
                ensure_runs_cache(conn)
            for run_id in ids:
                if is_registry and not (run_id in kept and _lists_another(conn, run_id)):
                    capsule_index.remove_run(conn, run_id)
                if run_id not in kept:
                    remove(conn, run_id)
            if _would_remove(conn, remove, doubt):
                remains.append("local-lineage" if is_registry else "local-metadata-store")
            if is_registry and _search_index_keeps(conn, doubt, unsure=False):
                remains.append("local-search-index")
            conn.commit()
        finally:
            conn.close()
        _scrub_one(path, vacuum=True)
    return remains, sorted({name for names in doubt.values() for name in names})


def _lists_another(conn: sqlite3.Connection, run_id: str) -> bool:
    """Whether the runs-cache row of *run_id* shows a capsule not named after it.

    By name, not by path: a restored row can show the path the store had elsewhere.
    """
    row = conn.execute(
        "SELECT capsule_path FROM runs_cache WHERE run_id = ?", (run_id,)
    ).fetchone()
    return bool(row and row[0]) and Path(row[0]).name != run_id


def _vacuum_database(conn: sqlite3.Connection) -> None:
    """Optimize the search index, ``VACUUM`` the database and empty its log.

    The scrub of a delete or a sweep. ``VACUUM`` leaves out free space, where
    zeroing alone leaves copies of rows that SQLite has moved. The search index
    can still hold words of deleted runs: only its rebuild removes them.
    """
    conn.execute("PRAGMA secure_delete=ON")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'capsule_fts'").fetchone():
        # FTS5 only marks a term deleted until its segments are merged.
        conn.execute("INSERT INTO capsule_fts(capsule_fts) VALUES('optimize')")
        conn.commit()
    conn.execute("VACUUM")
    if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
        raise sqlite3.OperationalError("write-ahead log still in use by a reader")


def _scrub_one(path: Path, *, vacuum: bool = False, rewrite: bool = False) -> None:
    conn = connect_sqlite(path)
    try:
        if vacuum:
            _vacuum_database(conn)
        else:
            scrub_database(conn, rewrite=rewrite)  # the index is merged only if rows left it
    finally:
        conn.close()


#: A file beside the registry, there from before a purge commits until every
#: database has been ``VACUUM``ed. An interrupted or failed delete or sweep leaves
#: it, and so does a server's delete, whose background scrub does not ``VACUUM``.
_SCRUB_PENDING = "scrub-pending"


def _scrub_marker() -> Path:
    return registry_db_path().with_name(_SCRUB_PENDING)


def scrub_pending() -> bool:
    """Whether rows were purged and no ``VACUUM`` of the databases has succeeded since."""
    return os.path.lexists(_scrub_marker())


def _note_scrub_pending() -> None:
    """Best effort: a delete on a full volume has to go through.

    Each note is new, so that a scrub can tell one made while it ran.
    """
    try:
        _scrub_marker().write_text(uuid.uuid4().hex, encoding="ascii")
    except OSError as exc:
        log.warning("retention: could not note that a scrub is due: %s", exc)


@dataclass(frozen=True)
class ScrubJob:
    """What one :func:`scrub` covers, resolved when it was asked for."""

    databases: tuple[Path, ...]
    marker: Path
    #: ``VACUUM`` each database, as a delete and a sweep do. It holds the write
    #: lock while it copies the file, so a server's background scrub does not.
    vacuum: bool = False
    #: Rebuild the search index too (:func:`rewrite_beside`).
    rewrite: bool = False

    def _note(self) -> bytes | None:
        try:
            return self.marker.read_bytes()
        except OSError:
            return None

    def _settle(self, noted: bytes | None) -> None:
        """Remove the note that was read as *noted*, unless another was made since.

        A note made meanwhile is of rows the caller may not have covered.
        """
        if noted is not None and self._note() == noted:
            with contextlib.suppress(OSError):
                self.marker.unlink()

    def run(self) -> list[str]:
        """Scrub the databases; one message for each that failed. Never raises."""
        noted = self._note()
        failures: list[str] = []
        for path in self.databases:
            try:
                if path.exists():
                    _scrub_one(path, vacuum=self.vacuum, rewrite=self.rewrite)
            except Exception as exc:  # noqa: BLE001 -- the purge already happened
                log.warning("retention: could not scrub %s: %s", path, exc)
                failures.append(f"{path}: {exc}")
        if self.vacuum and not failures:  # only a VACUUM settles the note
            self._settle(noted)
        return failures


def scrub_job(registry_path: Path | None = None) -> ScrubJob:
    """The databases a scrub covers. *registry_path* is another server registry."""
    paths = [registry_db_path(), metadata_db_path(), cache_db_path(), default_jobs_db_path()]
    if registry_path is not None and registry_path.resolve() != paths[0].resolve():
        paths.insert(0, registry_path)
    return ScrubJob(tuple(paths), _scrub_marker())


def scrub_advice(failure: str) -> str:
    """What clears the database of *failure*, one of :func:`scrub`'s messages."""
    path = Path(failure.partition(": ")[0])
    known = (registry_db_path(), metadata_db_path(), cache_db_path(), default_jobs_db_path())
    named = None if path in known else ("--db-path", path)
    return f"run `{nova_command('nova search', options=['--reindex', '--all', named])}`"


def scrub_note() -> bytes | None:
    """The note that a scrub is due, to give to :func:`rewrite_beside`."""
    return scrub_job()._note()


def rewrite_beside(registry_path: Path, *, noted: bytes | None = None) -> list[str]:
    """Compact the databases other than *registry_path*, for the offline repair step.

    ``nova search --reindex --all`` rewrites the registry itself. Returns one
    message per database that could not be rewritten; never raises.

    Pass *noted*, the :func:`scrub_note` read before that rewrite, only when the
    registry was compacted: the note is then removed if every database here is.
    """
    job = scrub_job(registry_path)
    others = tuple(p for p in job.databases if p.resolve() != registry_path.resolve())
    failures = replace(job, databases=others, rewrite=True).run()
    if not failures:
        job._settle(noted)
    return failures


def scrub(registry_path: Path | None = None) -> list[str]:
    """Rewrite each derived database after a delete or a sweep.

    ``VACUUM`` copies the whole file: the time grows with the database size, it
    needs that much free disk again, and writers wait while it runs. It is
    therefore run once per sweep, not once per capsule. It reduces what is left
    of deleted text: words can stay in the search index until
    ``nova search --reindex --all``. Returns one message per database that could
    not be scrubbed; never raises.
    """
    return replace(scrub_job(registry_path), vacuum=True).run()
