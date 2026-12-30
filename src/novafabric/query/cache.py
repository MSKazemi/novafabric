"""Persistent row cache for the `nova query` index (ADR-0225).

`run_query` used to re-scan and re-parse every capsule on every invocation.
ADR-0225 measured where that time goes: **discovery is 7.7% of the scan and
parsing is 92%**, so a cache that skips re-parsing unchanged capsules removes
roughly 13× of the scan work while still visiting every directory.

The design constraints, all from ADR-0225:

* **D2 — the cache lives outside the capsule directory.** Capsules are signed
  evidence and stay read-only; the cache goes under :func:`nova_home`.
* **D3 — degrade to correct, never to fast.** Any problem — unreadable file,
  schema mismatch, a row whose capsule is gone — falls back to a full scan.
  Wrong-but-fast is the one outcome an evidence tool may not produce.
* **D4 — single writer, many readers.** SQLite in WAL mode. A process that
  cannot take the write lock serves its query from a full scan rather than
  blocking: a query is a read and must never fail because another query was
  refreshing a cache.

## What counts as "unchanged" — a correction to ADR-0225 D1

D1 specified re-parsing a capsule "only if its **directory** mtime changed".
That is not sufficient, and the gap is reachable rather than theoretical:

    append to an existing scores.jsonl  ->  directory mtime does NOT change
    create a new file in the directory  ->  directory mtime changes

``eval.scores.append_score`` opens the file in ``"a"`` mode. So the *first*
score on a capsule creates ``scores.jsonl`` and moves the directory mtime, and
**every score after that is invisible** to a directory-mtime check —
``nova query 'avg(score[x])'`` would serve a stale answer indefinitely.

The ADR reasoned correctly about ``capsule.json`` being rewritten in place by
``ParentCapsuleTracker`` (caught, because that uses ``os.rename()``), and
generalised from that one mutation to the directory. ``scores.jsonl`` mutates
differently.

So the signature covers the **files the indexer actually reads** as well as the
directory, and pairs each mtime with a size. The size makes an append detectable
even inside the filesystem's mtime granularity, which closes the hole ADR-0225
lists under its own Consequences ▸ Negative.

The extra cost is four `stat` calls per capsule instead of one — still nothing
against the parse it avoids, which is the 92%.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from pathlib import Path

from novafabric._paths import nova_home
from novafabric._sqlite_util import refuse_database_in_sealed_capsule
from novafabric._utf8 import encodable
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.eval.score_store import ScoreKey, score_store, stored_score_keys
from novafabric.query.errors import QueryExecutionError, QueryIndexError, QueryNotReadyError
from novafabric.query.indexer import (
    INDEXED_FILENAMES,
    UNUSABLE_CAPSULE_ERRORS,
    CallRow,
    IndexRows,
    RunDates,
    ScoreRow,
    UnusableCapsule,
    each_capsule,
    manifest_stamp,
    note_unusable,
    run_dates_of,
    scan_capsule,
    warn_unusable,
)

logger = logging.getLogger(__name__)

#: Bumped whenever the cache's own table layout changes. A mismatch discards
#: the cache wholesale rather than mixing generations (ADR-0225 D3).
CACHE_SCHEMA_VERSION = 1

#: Bumped whenever the *indexer* changes what it extracts. Stored alongside the
#: schema version because a NovaFabric upgrade can change the meaning of a row
#: without changing the table it lives in.
#:
#: ``2`` (ADR-0233): ``CallRow``/``ScoreRow`` gained ``parent_run_id`` and the
#: child-count fields, which the tree scopes read. The bump is load-bearing
#: rather than ceremonial: ``_CALL_FIELDS`` is derived from the dataclass, so a
#: row cached at version 1 has fewer values and would rehydrate with the new
#: fields silently defaulted to ``None`` — every capsule would then look like a
#: root, and a ``root``/``tree`` query would answer confidently and wrongly from
#: a warm cache. That is the wrong-but-fast outcome ADR-0225 D3 forbids.
#:
#: ⚠ Not every feature warrants this. ADR-0236's ``ratio()`` asks for a bump too,
#: and does **not** get one: it is arithmetic over already-extracted aggregates
#: and extracts nothing new, so bumping would discard every user's cache for no
#: reason. The test decides it: *did the indexer learn to read something?*
#:
#: ``3`` (ADR-0305): the indexer no longer emits a row for a ``transport``
#: model-call record (the wire hook's copy of an SDK call). Load-bearing: the
#: same capsule now yields fewer rows, so a version-2 cache would keep serving
#: the doubled call counts and the latency averaged over the duplicates.
#:
#: ``4`` (ADR-0119 corrections): a score whose ``score_id`` a later record
#: ``supersedes`` is no longer indexed. Load-bearing: a version-3 cache would keep
#: averaging the original with its correction.
#:
#: ``6``: scores of a sealed capsule are read from the score store too, and a row
#: records the store files it was built from.
#:
#: ``5``: a number that is not finite (``.nan``, ``.inf``) or does not fit a float is
#: indexed as missing. A version-4 cache would keep serving it.
#:
#: ``7``: ``total_tokens`` is missing when a call did not report both counts, and a 0
#: that ``nova.usage`` does not state is missing too. A version-6 cache would keep
#: serving part of a call's tokens as its total.
#:
#: ``8``: a score row carries its subject and whether it is an imported human score. A
#: version-7 cache would report no disagreement and no import.
#:
#: ``9``: a lone surrogate in a text value is indexed as U+FFFD. A version-8
#: cache may hold the surrogate, which the in-memory index cannot take.
#:
#: ``10``: a call row says whether it is the row of a capsule with no model call. A
#: version-9 cache would rehydrate that row as a call.
INDEXER_SCHEMA_VERSION = 10

#: Files whose content the indexer reads. Any change to one of these changes the
#: rows a capsule contributes, so each is part of the signature.
#:
#: Derived from the indexer rather than restated here: two lists of the same fact
#: agree until one of them is edited, and the divergence would be silent — a file
#: read but unsigned-for makes the cache serve stale rows, which is the one
#: outcome ADR-0225 D3 forbids. ``tests/query/test_indexer_signature_coupling.py``
#: fails if the indexer ever reads outside this set.
_INDEXED_FILES = INDEXED_FILENAMES

_CALL_FIELDS = tuple(f.name for f in dataclass_fields(CallRow))
_SCORE_FIELDS = tuple(f.name for f in dataclass_fields(ScoreRow))

# One row per capsule, holding all of its rows in a single payload. Storing one
# payload per *index row* was measured at 30 ms of JSON decoding for 2,000
# capsules — the cache would have been trading capsule parsing for payload
# parsing. One decode per capsule instead of one per row removes most of that.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS capsules (
    capsule_key TEXT PRIMARY KEY,
    signature   TEXT NOT NULL,
    payload     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_dates (
    capsule_key TEXT PRIMARY KEY,
    stamp       TEXT NOT NULL,
    created     REAL NOT NULL,
    finished    REAL
) WITHOUT ROWID;
"""


def cache_db_path() -> Path:
    """Location of the query row cache: ``$NOVAFABRIC_HOME/query-index.db``."""
    return nova_home() / "query-index.db"


def _storable(key: str) -> bool:
    """Whether SQLite can hold *key*: a path that is not UTF-8 arrives with surrogates.

    Such a capsule is read every time, and nothing of it is ever cached.
    """
    return str(encodable(key)) == key


def forget_capsule(conn: sqlite3.Connection, capsule_dir: Path) -> None:
    """Drop one capsule's cached rows (a purge). No commit."""
    key = f"{capsule_dir.parent.resolve()}/{capsule_dir.name}"
    if not _storable(key):
        return
    for table in ("capsules", "run_dates"):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone():
            conn.execute(f"DELETE FROM {table} WHERE capsule_key = ?", (key,))  # noqa: S608


def capsule_signature(capsule_dir: Path) -> str:
    """Return a change signature for one capsule directory.

    Covers the directory (so a created or deleted file is caught) and every file
    the indexer reads (so an in-place append is caught — see the module
    docstring). Each contributes ``mtime_ns`` and ``size``; a missing file
    contributes a stable placeholder, so its later appearance is a change.
    """
    return _signature(str(capsule_dir))[0]


def _signature(capsule_dir: str) -> tuple[str, int]:
    """:func:`capsule_signature`, and the bytes of the files it covers."""
    parts: list[str] = []
    size = 0
    try:
        parts.append(f"d:{os.stat(capsule_dir).st_mtime_ns}")
    except OSError:
        parts.append("d:-")
    for name in _INDEXED_FILES:
        try:
            st = os.stat(f"{capsule_dir}/{name}")
            parts.append(f"{name}:{st.st_mtime_ns}:{st.st_size}")
            size += st.st_size
        except OSError:
            parts.append(f"{name}:-")
    return "|".join(parts), size


def _store_stamps(capsule_dir: Path) -> list[list[str]]:
    """``[run_id, seal_id, revision]`` of each score-store entry of a capsule.

    The store is outside the capsule, so the directory signature cannot see it. Taken
    before the rows are read: a later append then costs a rescan, never a stale row.
    """
    store = score_store()
    return [
        [key.run_id, key.seal_id, store.revision(key)] for key in stored_score_keys(capsule_dir)
    ]


def _encode(calls: list[CallRow], scores: list[ScoreRow], stamps: list[list[str]]) -> str:
    """Serialize one capsule's index rows as a single compact payload.

    Rows are stored positionally rather than as objects: the field names are
    already pinned by ``_CALL_FIELDS`` / ``_SCORE_FIELDS``, and repeating them
    per row would dominate the payload.
    """
    return json.dumps(
        {
            "calls": [[getattr(r, f) for f in _CALL_FIELDS] for r in calls],
            "scores": [[getattr(r, f) for f in _SCORE_FIELDS] for r in scores],
            "stores": stamps,
        },
        separators=(",", ":"),
    )


def _decode(payload: str) -> tuple[list[CallRow], list[ScoreRow]]:
    """Rebuild one capsule's index rows. Raises on anything malformed.

    The caller treats a raised error as "rescan this capsule" — a damaged
    payload is a cache problem, never a query failure (D3).
    """
    data = json.loads(payload)
    store = score_store()
    if any(
        store.revision(ScoreKey(run_id, seal_id)) != revision
        for run_id, seal_id, revision in data["stores"]
    ):
        raise ValueError("the score store changed")
    return (
        [CallRow(**dict(zip(_CALL_FIELDS, values))) for values in data["calls"]],
        [ScoreRow(**dict(zip(_SCORE_FIELDS, values))) for values in data["scores"]],
    )


def _open(path: Path, *, write: bool, wait_s: float = 0.0) -> sqlite3.Connection | None:
    """Open the cache, returning ``None`` when it cannot be used.

    Never raises for a cache problem: an unusable cache is a performance
    outcome, not a correctness one (D3). ``write=True`` additionally takes the
    write lock immediately; failing to get it within *wait_s* returns ``None`` so the
    caller serves from a full scan instead of waiting (D4).

    Deliberately not a context manager. Wrapping the caller's body would mean
    catching *its* exceptions too, and a ``@contextmanager`` cannot both handle
    a thrown-in error and yield a fallback value.
    """
    conn: sqlite3.Connection | None = None
    try:
        refuse_database_in_sealed_capsule(path)
    except SealedCapsuleError as exc:
        logger.warning("query cache not used: %s", exc)
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None puts transaction control here rather than in the
        # driver's implicit handling, which BEGIN IMMEDIATE below depends on.
        conn = sqlite3.connect(
            path, timeout=wait_s if write else 5.0, isolation_level=None
        )
        conn.execute("PRAGMA secure_delete=ON")  # zero what is deleted
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SCHEMA)
        if write:
            # Take the write lock now rather than on first write, so contention
            # surfaces here — where it can be declined instead of waited on.
            conn.execute("BEGIN IMMEDIATE")
        if not _prepare_versions(conn, write=write):
            _close(conn)
            return None
        return conn
    except (sqlite3.Error, OSError) as exc:
        logger.debug("query cache unavailable (%s): serving from a full scan", exc)
        _close(conn)
        return None


def _close(conn: sqlite3.Connection | None) -> None:
    """Close a cache connection, discarding any error — closing cannot fail a query."""
    if conn is None:
        return
    try:
        conn.close()  # an open transaction is rolled back by close()
    except sqlite3.Error:
        pass


def _prepare_versions(conn: sqlite3.Connection, *, write: bool) -> bool:
    """Check the cache's generation, and on the write path adopt it.

    A cache written by a different schema or a different indexer is discarded
    wholesale (D3): mixing generations of extracted rows would produce answers
    that belong to neither generation. Readers simply decline a foreign cache —
    they have no business rewriting one — and fall back to a full scan.
    """
    expected = {
        "cache_schema_version": str(CACHE_SCHEMA_VERSION),
        "indexer_schema_version": str(INDEXER_SCHEMA_VERSION),
    }
    stored = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    if stored == expected:
        return True
    if not write:
        return False
    for table in ("capsules", "run_dates", "meta"):
        conn.execute(f"DELETE FROM {table}")  # noqa: S608 — fixed literals
    conn.executemany(
        "INSERT INTO meta (key, value) VALUES (?, ?)", sorted(expected.items())
    )
    return True


def _parent(capsule_key: str) -> str:
    """The resolved capsule directory a key was discovered under."""
    return capsule_key.rpartition("/")[0]


#: Capsules parsed, or bytes of their files, between two writes of the cache, so that
#: their rows are not all held.
_WRITE_BATCH = 500
_WRITE_BATCH_BYTES = 16 * 1024 * 1024

#: ``progress(done, total)``: how far a scan is in the runs it reads.
Progress = Callable[[int, int], None]


@dataclass(frozen=True)
class UnfinishedScan:
    """What a scan would have read, had it been allowed to index all the new capsules."""

    capsule_dir: Path
    since_epoch: float | None
    newest_first: bool


@dataclass
class ScanLimits:
    """What one scan may read, for a server; the command line has no limit.

    The work of a scan is then bounded by these numbers, not by the size of the store.
    """

    #: Capsules looked at, after those whose run started before the window are left out.
    capsules: int
    #: Index rows (model calls and scores) decoded.
    rows: int
    #: Capsules that are not in the row cache yet: how many, and the bytes of their files.
    new_capsules: int
    new_bytes: int
    #: Bytes of the indexed files of one capsule. A larger one is unusable.
    capsule_bytes: int
    #: Raises :class:`QueryIndexError` for a capsule that is too large to parse.
    check: Callable[[Path], None]
    #: Damaged capsules by key, so that they do not use up ``new_capsules`` every time:
    #: the signature and store stamps they had, and the reason. One dict per server.
    damaged: dict[str, tuple[str, list[list[str]], str]] = field(default_factory=dict)
    #: When each run started, so that a manifest is opened once. One per server.
    dates: RunDateStore = field(default_factory=lambda: RunDateStore())
    #: ``(done, total)`` while another scan is filling the index. An aggregate that needs a
    #: run not indexed yet is then refused before it reads rows, and a list is made of what
    #: is indexed.
    filling: tuple[int, int] | None = None
    #: Set by a scan that left capsules unread because they are not indexed yet.
    unfinished: UnfinishedScan | None = None
    #: ``(done, total)`` runs at that point.
    reached: tuple[int, int] = (0, 0)


class RunDateStore:
    """The start and end of runs by their own manifest, each manifest read once.

    The time of a file or directory says nothing: a copy or a restore can give it any
    date. The dates are held for one server and kept in the cache file, by the stamp of
    the manifest they were read from; without that file they are read again.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._known: dict[str, tuple[str, RunDates]] = {}
        self._loaded: set[str] = set()

    def of(
        self, base_dir: Path, names: list[str], *, every: bool = False
    ) -> dict[str, RunDates | None]:
        """The dates of the runs *names* of *base_dir*; ``None`` when they are not certain.

        A directory that is not a capsule is left out. With *every*, *names* are all the
        directories there are, and what is kept of others is dropped.
        """
        base = str(base_dir.resolve())
        path = self._path if self._path is not None else cache_db_path()
        if base not in self._loaded:
            self._loaded.add(base)
            for key, known in _load_dates(path, base).items():
                self._known.setdefault(key, known)
        found: dict[str, RunDates | None] = {}
        fresh: dict[str, tuple[str, RunDates]] = {}
        for name in names:
            key = f"{base}/{name}"
            try:
                stamp = manifest_stamp(key)
            except OSError:
                found[name] = None
                continue
            if stamp is None:
                continue
            text = ":".join(map(str, stamp))
            known_run = self._known.get(key)
            if known_run is not None and known_run[0] == text:
                found[name] = known_run[1]
                continue
            dates = found[name] = run_dates_of(base_dir / name, stamp)
            if dates is not None:
                fresh[key] = self._known[key] = (text, dates)
        gone: list[str] = []
        if every:
            here = {f"{base}/{name}" for name in found}
            gone = [key for key in list(self._known) if _parent(key) == base and key not in here]
            for key in gone:
                self._known.pop(key, None)
        if fresh or gone:
            _save_dates(path, fresh, gone)
        return found


def _load_dates(path: Path, base: str) -> dict[str, tuple[str, RunDates]]:
    conn = _open(path, write=False) if _storable(base) else None
    if conn is None:
        return {}
    try:
        return {
            key: (stamp, RunDates(created, finished))
            for key, stamp, created, finished in conn.execute(
                "SELECT capsule_key, stamp, created, finished FROM run_dates"
                " WHERE capsule_key > ? AND capsule_key < ?",
                (f"{base}/", f"{base}0"),  # "0" comes after "/"
            )
            if _parent(key) == base
        }
    except sqlite3.Error as exc:
        logger.debug("run dates unreadable (%s): reading the manifests", exc)
        return {}
    finally:
        _close(conn)


def _save_dates(path: Path, fresh: dict[str, tuple[str, RunDates]], gone: list[str]) -> None:
    """Best effort, as :func:`_write_back`: what is not saved is read again later."""
    conn = _open(path, write=True)
    if conn is None:
        return
    try:
        conn.executemany(
            "DELETE FROM run_dates WHERE capsule_key = ?", [(k,) for k in gone if _storable(k)]
        )
        conn.executemany(
            "INSERT OR REPLACE INTO run_dates VALUES (?, ?, ?, ?)",
            # Under the write lock: a run purged meanwhile must not come back.
            [
                (k, stamp, *dates)
                for k, (stamp, dates) in fresh.items()
                if _storable(k) and os.path.isdir(k)
            ],
        )
        conn.commit()
    except sqlite3.Error as exc:
        logger.debug("run dates not saved: %s", exc)
    finally:
        _close(conn)


class CapsuleScan:
    """One scan of a capsule directory, a capsule at a time and through the row cache.

    Iterate once; each step gives one capsule's rows and nothing is kept, so a consumer
    holds what it needs. The totals are complete when the iteration ends. Without
    *limits* it reads everything, as :func:`scan_capsule_dir_cached` does.

    Over a limit an aggregate has no answer (ADR-0234 D2: a total over some of the runs is
    not a total), so the iteration raises :class:`QueryExecutionError`, or
    :class:`QueryNotReadyError` when asking again helps. With *newest_first*, for a list
    of runs or values, it goes from the last directory name (for run ids, ULIDs, the
    newest) and stops, and :attr:`left_out` says why.
    """

    def __init__(
        self,
        capsule_dir: str | Path,
        *,
        limits: ScanLimits | None = None,
        since_epoch: float | None = None,
        newest_first: bool = False,
        use_cache: bool = True,
        rebuild: bool = False,
        cache_path: Path | None = None,
        progress: Progress | None = None,
        write_wait_s: float = 0.0,
    ) -> None:
        self._base = Path(capsule_dir)
        if not self._base.is_dir():
            raise QueryIndexError(f"capsule directory not found: {self._base}")
        self._limits = limits
        self._since = since_epoch
        self._newest_first = newest_first
        self._use_cache = use_cache
        self._rebuild = rebuild
        self._path = cache_path if cache_path is not None else cache_db_path()
        #: Called after each capsule that was parsed, not for those already indexed.
        self._progress = progress
        #: How long to wait for another writer of the cache. A query does not wait.
        self._write_wait_s = write_wait_s
        #: False when parsed rows could not be written to the cache.
        self.saved = True
        self.capsule_count = 0
        self.unusable: list[UnusableCapsule] = []
        #: Why runs are missing from a *newest_first* scan; empty when none are.
        self.left_out: list[str] = []

    def _names(self) -> tuple[list[str], list[str]]:
        """Every capsule directory name, and those to look at, both sorted."""
        with os.scandir(self._base) as entries:
            # The same rule as scan_capsule_dir: a linked entry is never listed.
            every = sorted(e.name for e in entries if e.is_dir(follow_symlinks=False))
        if self._limits is None:
            return every, every
        chosen = every
        if self._since is not None:
            chosen = self._from_the_window(every, self._since, self._limits.dates)
        most = self._limits.capsules
        if len(chosen) > most:
            what = f"{len(chosen):,} runs to read, and one request reads at most {most:,}"
            if not self._newest_first:
                raise QueryExecutionError(self._narrow(what))
            self.left_out.append(f"there are {what}: those with the latest run ids")
            chosen = chosen[-most:]
        return every, chosen

    def _from_the_window(self, every: list[str], since: float, dates: RunDateStore) -> list[str]:
        """*every* without the runs that started before *since*, by their own manifest.

        A run whose date is not certain stays in, so none is left out unseen.
        """
        return [
            name
            for name, found in dates.of(self._base, every, every=True).items()
            if found is None or found.created >= since
        ]

    def __iter__(self) -> Iterator[tuple[list[CallRow], list[ScoreRow]]]:
        if not self._use_cache:
            for parsed in each_capsule(self._base, self.unusable):
                self.capsule_count += 1
                yield parsed
            return
        every, chosen = self._names()
        limits = self._limits
        # The base is resolved once and child keys are built by name: resolving each
        # child was measured at 16.8 ms per 2,000 capsules, against 0.1 ms for the join.
        base = str(self._base.resolve())
        cached = None if self._rebuild else _open(self._path, write=False)
        if (
            limits is not None
            and limits.filling is not None
            and not self._newest_first
            and self._any_unindexed(base, chosen, cached, limits)
        ):
            _close(cached)
            raise _not_ready(*limits.filling)
        refreshed: dict[str, tuple[str, str]] = {}
        dead: set[str] = set()  # damaged: a row from before the damage is pruned
        rows = new_capsules = new_bytes = batch_bytes = unread = 0
        try:
            for position, name in enumerate(
                reversed(chosen) if self._newest_first else chosen, start=1
            ):
                key = f"{base}/{name}"
                child = self._base / name
                signature, size = _signature(str(child))
                if limits is not None and size > limits.capsule_bytes:
                    self._skip(child, QueryIndexError("over the size limit of one run"))
                    continue
                found = _cached_rows(cached, key, signature)
                if found is None:
                    if limits is not None:
                        known = _known_damage(limits, key, child, signature)
                        if known is not None:
                            self._skip(child, QueryIndexError(known))
                            dead.add(key)
                            continue
                        if not _is_capsule(key):
                            continue
                        if new_capsules >= limits.new_capsules or new_bytes >= limits.new_bytes:
                            if self._newest_first:
                                unread += 1
                                continue
                            unread = len(chosen) - position + 1
                            break
                        new_bytes += size
                    stamps: list[list[str]] = []
                    try:
                        if limits is not None:
                            limits.check(child)
                        stamps = _store_stamps(child)
                        found = scan_capsule(child)
                    except UNUSABLE_CAPSULE_ERRORS as exc:
                        self._skip(child, exc)
                        dead.add(key)
                        if limits is not None and not _may_pass(exc):
                            limits.damaged[key] = (signature, stamps, str(exc))
                        continue
                    if found is None:
                        new_bytes -= size if limits is not None else 0
                        continue  # not a capsule, so it is not read
                    new_capsules += 1
                    refreshed[key] = (signature, _encode(*found, stamps))
                    batch_bytes += size
                    if len(refreshed) >= _WRITE_BATCH or batch_bytes >= _WRITE_BATCH_BYTES:
                        self._write(refreshed, set())
                        refreshed, batch_bytes = {}, 0
                    if self._progress is not None:
                        self._progress(position, len(chosen))
                rows += len(found[0]) + len(found[1])
                if limits is not None and rows > limits.rows:
                    what = f"more than {limits.rows:,} model calls and scores to read"
                    if not self._newest_first:
                        raise QueryExecutionError(self._narrow(what))
                    self.left_out.append(f"there are {what}: only the latest runs were read")
                    break
                self.capsule_count += 1
                yield found
        finally:
            stale = _stale_keys(cached, base, every, dead)
            _close(cached)
            if refreshed or stale or self._rebuild:
                self._write(refreshed, stale, rebuilt=(
                    (base, {f"{base}/{n}" for n in every} - dead) if self._rebuild else None
                ))
            if limits is not None:
                here = {f"{base}/{n}" for n in every}
                for key in list(limits.damaged):  # shared with the scan that fills the index
                    if key not in here:
                        limits.damaged.pop(key, None)
            warn_unusable(self.unusable)
        if unread and limits is not None:
            limits.unfinished = UnfinishedScan(self._base, self._since, self._newest_first)
            limits.reached = (len(chosen) - unread, len(chosen))
            not_ready = _not_ready(*limits.reached)
            if not self._newest_first:
                raise not_ready
            self.left_out.append(str(not_ready))

    def _any_unindexed(
        self, base: str, names: list[str], cached: sqlite3.Connection | None, limits: ScanLimits
    ) -> bool:
        """Does a run of *names* still have to be parsed? Reads no rows.

        From the last name: the scan that fills the index gets to it at the end.
        """
        for name in reversed(names):
            key = f"{base}/{name}"
            signature, size = _signature(key)
            if size > limits.capsule_bytes or _is_cached(cached, key, signature):
                continue
            if _known_damage(limits, key, self._base / name, signature) is None and _is_capsule(
                key
            ):
                return True
        return False

    def _write(
        self,
        refreshed: dict[str, tuple[str, str]],
        stale: set[str],
        rebuilt: tuple[str, set[str]] | None = None,
    ) -> None:
        stored = _write_back(
            self._path, refreshed, stale, rebuilt=rebuilt, wait_s=self._write_wait_s
        )
        if refreshed and not stored:
            self.saved = False

    def _skip(self, child: Path, exc: Exception) -> None:
        self.unusable.append(note_unusable(child, exc))

    def _narrow(self, what: str) -> str:
        how = (
            "Use a later `since`"
            if self._since is not None
            else "Set `since` to read only the latest runs, for example `7d` (it has this "
            "effect with the scope `node`; the other scopes read every run)"
        )
        return (
            f"no figure was computed: {what}. {how}, or run `nova query` on the server's "
            "machine, which has no such limit"
        )


def _not_ready(done: int, total: int) -> QueryNotReadyError:
    return QueryNotReadyError(
        f"the query index is still being built: {done:,} of {total:,} runs are in it; ask again",
        done=done,
        total=total,
    )


def _is_capsule(key: str) -> bool:
    """Whether the directory *key* has a manifest; one that cannot be looked into may."""
    try:
        return manifest_stamp(key) is not None
    except OSError:
        return True


def _is_cached(conn: sqlite3.Connection | None, key: str, signature: str) -> bool:
    if not _storable(key):
        return True  # there is nothing a filling scan could add for it
    if conn is None:
        return False
    try:
        return conn.execute(
            "SELECT 1 FROM capsules WHERE capsule_key = ? AND signature = ?", (key, signature)
        ).fetchone() is not None
    except sqlite3.Error:
        return False


def _cached_rows(
    conn: sqlite3.Connection | None, key: str, signature: str
) -> tuple[list[CallRow], list[ScoreRow]] | None:
    """The stored rows of an unchanged capsule; ``None`` means it has to be scanned."""
    if conn is None or not _storable(key):
        return None
    try:
        found = conn.execute(
            "SELECT payload FROM capsules WHERE capsule_key = ? AND signature = ?",
            (key, signature),
        ).fetchall()
        return _decode(found[0][0]) if found else None
    except (sqlite3.Error, KeyError, TypeError, ValueError, RecursionError) as exc:
        # A damaged cache or payload is a cache problem, not a query failure (D3).
        logger.debug("query cache row unusable for %s (%s): rescanning", key, exc)
        return None


def _stale_keys(
    conn: sqlite3.Connection | None, base: str, names: list[str], dead: set[str]
) -> set[str]:
    """Cached capsules of *base* that are gone or damaged.

    One cache file serves every capsule directory: only this directory's own children
    can be stale here, never a sibling's or a nested directory's.
    """
    if conn is None:
        return set()
    live = {f"{base}/{name}" for name in names} - dead
    try:
        return {
            key
            for (key,) in conn.execute("SELECT capsule_key FROM capsules")
            if _parent(key) == base and key not in live
        }
    except sqlite3.Error as exc:
        logger.debug("query cache unreadable (%s): nothing pruned", exc)
        return set()


def _may_pass(exc: BaseException) -> bool:
    """Is this damage an I/O error, which can go away while the files stay the same?"""
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, OSError):
            return True
        cause = cause.__cause__
    return False


def _known_damage(limits: ScanLimits, key: str, child: Path, signature: str) -> str | None:
    """Why this unchanged capsule could not be indexed last time, or ``None``."""
    known = limits.damaged.get(key)
    if known is None or known[0] != signature:
        return None
    try:
        return known[2] if known[1] == _store_stamps(child) else None
    except UNUSABLE_CAPSULE_ERRORS:
        return known[2]


def scan_capsule_dir_cached(
    capsule_dir: str | Path,
    *,
    use_cache: bool = True,
    rebuild: bool = False,
    cache_path: Path | None = None,
) -> IndexRows:
    """Scan a capsule directory, reusing cached rows for unchanged capsules.

    Equivalent to :func:`~novafabric.query.indexer.scan_capsule_dir` in every
    observable way — the cache changes how long the answer takes, never what it
    is. ``use_cache=False`` takes the plain scan; ``rebuild=True`` ignores the
    stored rows and rewrites them.
    """
    scan = CapsuleScan(
        capsule_dir, use_cache=use_cache, rebuild=rebuild, cache_path=cache_path
    )
    calls: list[CallRow] = []
    scores: list[ScoreRow] = []
    for capsule_calls, capsule_scores in scan:
        calls.extend(capsule_calls)
        scores.extend(capsule_scores)
    return IndexRows(
        calls=calls, scores=scores, capsule_count=scan.capsule_count, unusable=scan.unusable
    )


def _write_back(
    path: Path,
    refreshed: dict[str, tuple[str, str]],
    stale: set[str],
    *,
    rebuilt: tuple[str, set[str]] | None = None,
    wait_s: float = 0.0,
) -> bool:
    """Persist refreshed ``{key: (signature, payload)}`` and drop the *stale* keys.

    Returns whether it was written.

    After a rebuild, which read no stored row, *rebuilt* is the directory just scanned
    and its live keys: every other key directly under it is dropped too.

    Pruning is not housekeeping: ADR-0225 D3 forbids serving a row whose source
    capsule no longer exists, so removal happens in the same transaction as the
    refresh (OQ-2). The whole thing is best-effort — a cache that cannot be
    written has cost the query nothing but a rebuild next time (D4).
    """
    conn = _open(path, write=True, wait_s=wait_s)
    if conn is None:
        return False
    try:
        try:
            # A purge moves the capsule away before it forgets the row, so a
            # scan that began earlier must not write it back. Under the write lock.
            refreshed = {key: v for key, v in refreshed.items() if _storable(key)}
            gone = [key for key in refreshed if not Path(key).is_dir()]
            refreshed = {key: v for key, v in refreshed.items() if key not in gone}
            stale = {key for key in stale.union(gone) if _storable(key)}
            if rebuilt is not None:
                base, keep = rebuilt
                stored = [
                    row[0] for row in conn.execute("SELECT capsule_key FROM capsules")
                ]
                stale.update(
                    key for key in stored if _parent(key) == base and key not in keep
                )
            conn.executemany(
                "DELETE FROM capsules WHERE capsule_key = ?", [(key,) for key in stale]
            )
            conn.executemany(
                "INSERT OR REPLACE INTO capsules (capsule_key, signature, payload) "
                "VALUES (?, ?, ?)",
                [(key, *stored_row) for key, stored_row in refreshed.items()],
            )
            conn.commit()
            return True
        except sqlite3.Error as exc:
            logger.debug("query cache write failed (%s): cache left unchanged", exc)
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            return False
    finally:
        _close(conn)


__all__ = [
    "CACHE_SCHEMA_VERSION",
    "CapsuleScan",
    "INDEXER_SCHEMA_VERSION",
    "Progress",
    "RunDateStore",
    "ScanLimits",
    "UnfinishedScan",
    "cache_db_path",
    "capsule_signature",
    "scan_capsule_dir_cached",
]
