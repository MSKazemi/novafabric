"""Lightweight runs index stored in registry.db.

``nova serve`` populates this table from capsule.yaml files on startup and
keeps it current via the stats-refresh background thread.  All dashboard
``/api/runs`` queries read from here instead of doing O(N) disk scans.

The table is a *cache* — it is always rebuildable from the capsule filesystem
by calling :func:`build_runs_index`.  It must never be the source of truth.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import (
    CapsuleRootChangedError,
    capsule_roots_held,
    check_capsule_root_pins,
)
from novafabric._counts import MAX_COUNT, MISSING_COUNTS_FIELD, stored_count
from novafabric._stored_record import reading_stored_record, reading_stored_text
from novafabric._time_bounds import lower_bound, stored_time, upper_bound
from novafabric._utf8 import encodable
from novafabric.registry._index_stamp import StampedRead, current_stamp, stamped_size

logger = logging.getLogger(__name__)

_DDL = """
CREATE TABLE IF NOT EXISTS runs_cache (
    run_id              TEXT PRIMARY KEY,
    status              TEXT,
    created_at          TEXT,
    finished_at         TEXT,
    duration_ms         REAL,
    exit_code           INTEGER,
    model_call_count    INTEGER DEFAULT 0,
    tool_call_count     INTEGER DEFAULT 0,
    mutating_tool_count INTEGER DEFAULT 0,
    command_json        TEXT,
    novafabric_version  TEXT,
    capsule_path        TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_cache_created_at
    ON runs_cache(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_cache_status
    ON runs_cache(status);
CREATE INDEX IF NOT EXISTS idx_runs_cache_status_created_at
    ON runs_cache(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_cache_created_day
    ON runs_cache(substr(created_at, 1, 10));
"""

#: SQLite page cache of a connection that reads many runs, in KiB. Those queries walk
#: a date index and fetch one row per entry. When the rows were not stored in date order
#: (an import, a reindex) neighbouring entries lie on different pages, and with SQLite's
#: 2 MB default a table larger than that is read from disk about once per row. An upper
#: bound, not a reservation: a small index uses only the pages it has.
PAGE_CACHE_KIB = 16 * 1024

# Success semantics used by the report builders since v0.30: a run counts as a
# success when the process exited 0 or the capsule recorded status "ok".
# An adapter run can exit 0 and still not have finished ('partial').
_SUCCESS_SQL = (
    "((exit_code = 0 OR status = 'ok') AND "
    "COALESCE(status, '') NOT IN ('failure', 'partial', 'aborted'))"
)


def _count_sql(column: str) -> str:
    """*column* where it holds a count by :func:`stored_count`'s rule, else NULL.

    The write paths store nothing else; a row an earlier release wrote may, and
    text, ``inf`` or a huge number there skewed or broke every ``SUM``.
    """
    return (
        f"(CASE WHEN typeof({column}) = 'integer' AND {column} BETWEEN 0 AND {MAX_COUNT}"
        f" THEN {column} END)"
    )


MODEL_COUNT_SQL = _count_sql("model_call_count")
TOOL_COUNT_SQL = _count_sql("tool_call_count")
#: 1 for a run of which a count is not in the sums above, else 0.
MISSING_COUNTS_SQL = f"({MODEL_COUNT_SQL} IS NULL OR {TOOL_COUNT_SQL} IS NULL)"


def ensure_runs_cache(conn: sqlite3.Connection) -> None:
    """Create runs_cache table + indexes if they do not exist. Idempotent."""
    conn.executescript(_DDL)


def widen_page_cache(conn: sqlite3.Connection) -> None:
    """Let *conn* hold :data:`PAGE_CACHE_KIB` of pages. It changes no answer."""
    conn.execute(f"PRAGMA cache_size = -{PAGE_CACHE_KIB}")


def _stored_text(value: Any) -> Any:
    """A column value as SQLite can hold it: a surrogate in text is U+FFFD."""
    return encodable(value) if isinstance(value, str) else value


def _command_json(command: Any) -> str:
    """*command* as the column holds it, without surrogates, which would be answered."""
    text = json.dumps(command)
    if "\\ud" in text:  # an escaped surrogate; the parsed copy has no cycles
        text = json.dumps(encodable(json.loads(text)))
    return text


def _fits_column(value: object) -> bool:
    """Whether the index keeps what the helpers above pass through: no mapping or list,
    64 bits, and no bytes, which SQLite takes and no answer can carry."""
    if isinstance(value, int):
        return -(2**63) <= value < 2**63
    return value is None or isinstance(value, str | float)


def _unusable_columns(values: tuple[Any, ...]) -> list[str]:
    """The names of the :data:`_COLUMNS` whose value in *values* the index cannot hold."""
    return [
        name
        for name, value in zip(_COLUMNS.split(", "), values, strict=True)
        if not _fits_column(value)
    ]


def _unreadable_values(run_id: str, capsule_path: object) -> tuple[Any, ...]:
    """The row of a run that is listed with nothing read from its manifest."""
    from novafabric.serve.capsule_loader import UNREADABLE_STATUS  # noqa: PLC0415

    return (run_id, UNREADABLE_STATUS, *[None] * 9, capsule_path)


def manifest_run_id(manifest: dict[str, Any], directory_name: str) -> str | None:
    """The run_id *manifest* names, as text, else *directory_name*.

    A null or empty ``run_id`` names none, as an absent key does: as text it was
    ``None``, one id shared by every such capsule, so all but the first were skipped.

    ``None`` when what it names cannot be text of the index: a list or mapping (its
    printed form is an id nothing else knows the run by), bytes, a surrogate
    (replaced, the id would name no directory), or a number too long for ``str()``.
    """
    named = manifest.get("run_id")
    if named is None or named == "":
        return directory_name
    if isinstance(named, bytes | dict | list | tuple | set):
        return None
    try:
        text = str(named)
    except (ValueError, RecursionError):
        return None
    return text if _stored_text(text) == text else None


def run_id_of(
    manifest: dict[str, Any], directory_name: str, *, absent: str | None = None
) -> str:
    """The run_id a command about one capsule goes by, as text.

    A string is returned as written. *absent* (default: *directory_name*) when the
    manifest names none, and *directory_name* when what it names cannot be text
    (:func:`manifest_run_id`).
    """
    named = manifest.get("run_id")
    if named is None or named == "":
        return directory_name if absent is None else absent
    if isinstance(named, str):  # no surrogate is replaced here: each output does its own
        return named
    return manifest_run_id(manifest, directory_name) or directory_name


def upsert_run(conn: sqlite3.Connection, summary: dict[str, Any]) -> bool:
    """Insert or replace a run summary row. ``summary`` is a dict from
    :func:`~novafabric.serve.capsule_loader.list_run_summaries`.

    Returns ``False`` when a value cannot be held by the index: the run is then listed
    with status ``unreadable`` and nothing else, as :func:`index_runs` lists it.
    """
    cmd = summary.get("command")
    unusable: list[str] = []
    try:
        command_json = _command_json(cmd) if cmd is not None else None
    except (TypeError, ValueError, RecursionError):
        command_json = None
        unusable.append("command_json")
    values: tuple[Any, ...] = (
        summary.get("run_id"),
        _stored_text(summary.get("status")),
        _stored_text(stored_time(summary.get("created_at"))),
        _stored_text(stored_time(summary.get("finished_at"))),
        _stored_text(summary.get("duration_ms")),
        _stored_text(summary.get("exit_code")),
        stored_count(summary.get("model_call_count", 0)),
        stored_count(summary.get("tool_call_count", 0)),
        stored_count(summary.get("mutating_tool_count", 0)),
        command_json,
        _stored_text(summary.get("novafabric_version")),
        summary.get("capsule_path"),
    )
    unusable += _unusable_columns(values)
    if unusable:
        logger.warning(
            "runs index: run listed as unreadable: a value the index cannot hold (%s)",
            ", ".join(unusable),
        )
        values = _unreadable_values(values[0], values[-1])
    conn.execute(
        f"INSERT OR REPLACE INTO runs_cache ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        values,
    )
    return not unusable


def _forget_content(conn: sqlite3.Connection, run_id: str) -> None:
    """Remove the content index rows of a run that left the cache. Fail-open, like the index."""
    from novafabric.query.content_index import delete_run  # noqa: PLC0415

    try:
        delete_run(conn, run_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "runs index: could not clear content index rows of run %s: %s", run_id, exc
        )


def drop_if_capsule_gone(conn: sqlite3.Connection, run_id: str, capsule_dir: Path) -> bool:
    """Undo a row just upserted for a capsule that was deleted meanwhile.

    A delete moves the capsule away before it removes the rows. Call this after
    the upsert, while its transaction still holds the write lock.

    The upsert may have replaced the row of an earlier indexing, so the run's content
    rows go too: with no cache row left, a later prune would not find them.
    """
    if capsule_dir.is_dir():
        return False
    conn.execute("DELETE FROM runs_cache WHERE run_id = ?", (run_id,))
    _forget_content(conn, run_id)
    return True


class RunIdConflictError(ValueError):
    """Another capsule still on disk holds the index row of this run_id."""


def rival_holder(conn: sqlite3.Connection, run_id: str, capsule_dir: Path) -> Path | None:
    """The other capsule whose row *capsule_dir* may not take for *run_id*, else ``None``.

    The rule of :func:`index_runs`, for callers that index one capsule: without it
    any capsule claiming a run_id replaced that run's row.
    """
    row = conn.execute(
        "SELECT capsule_path FROM runs_cache WHERE run_id = ?", (run_id,)
    ).fetchone()
    holder = _row_owner(row[0]) if row else None
    if holder is None or holder == capsule_dir.resolve():
        return None
    if capsule_dir.name == run_id and holder.name != run_id:
        return None  # the run's own capsule takes the row back
    return holder


@dataclass(frozen=True)
class RunsIndexResult:
    """What one :func:`index_runs` scan did."""

    #: Rows inserted, refreshed, or (on a full pass) found to be right already.
    inserted: int
    #: Capsules skipped because another capsule already holds their run_id.
    conflicts: int


#: (run_id, capsule dir name) pairs already warned about, so the watcher's
#: poll (every few seconds) logs a standing conflict once, not on every pass.
_WARNED_CONFLICTS: set[tuple[str, str]] = set()
_WARNED_CONFLICTS_MAX = 4096


def _warn_conflict(run_id: str, holder: str, skipped: str) -> None:
    key = (run_id, skipped)
    if key in _WARNED_CONFLICTS:
        return
    if len(_WARNED_CONFLICTS) >= _WARNED_CONFLICTS_MAX:
        _WARNED_CONFLICTS.clear()
    _WARNED_CONFLICTS.add(key)
    # Directory names only, never full paths.
    logger.warning(
        "runs index: skipped capsule %s: run_id %s is already held by capsule %s",
        skipped,
        run_id,
        holder,
    )


def _row_owner(capsule_path: object) -> Path | None:
    """The capsule dir holding a row, or ``None`` when it is unknown or gone.

    A row whose capsule no longer exists (moved or deleted out of band) holds
    nothing: the capsule now carrying that run_id may take it over.
    """
    if not isinstance(capsule_path, str) or not capsule_path:
        return None
    path = Path(capsule_path)
    try:
        return path.resolve() if path.is_dir() else None
    except OSError:
        return None


def _held_under_name(capsule_path: object, name: str) -> bool:
    """Whether a row's stored capsule dir is named *name* (or names no dir at all)."""
    if not isinstance(capsule_path, str) or not capsule_path:
        return True  # an older row with no path: keep the O(new) skip
    return Path(capsule_path).name == name


_COLUMNS = (
    "run_id, status, created_at, finished_at, duration_ms, exit_code, model_call_count, "
    "tool_call_count, mutating_tool_count, command_json, novafabric_version, capsule_path"
)


def _row_is(conn: sqlite3.Connection, values: tuple[Any, ...]) -> bool:
    """Whether the stored row of the run ``values[0]`` already holds *values*."""
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM runs_cache WHERE run_id = ?", values[:1]
    ).fetchone()
    return row is not None and tuple(row) == values


def _has_stamp_column(conn: sqlite3.Connection) -> bool:
    return any(r[1] == "manifest_stamp" for r in conn.execute("PRAGMA table_info(runs_cache)"))


def _add_stamp_column(conn: sqlite3.Connection) -> bool:
    """Add ``manifest_stamp`` to the table if it lacks it; whether it is there now.

    Not part of ``_DDL``: only a full pass needs the column, and requests that read the
    index must not have to write. Whoever cannot add it (a read-only or busy registry)
    works without it, which costs reading every manifest. Every write that does not name
    the column, an earlier release's too, leaves it NULL: no stamp.
    """
    if not _has_stamp_column(conn):
        try:
            conn.execute("ALTER TABLE runs_cache ADD COLUMN manifest_stamp TEXT")
        except sqlite3.OperationalError as exc:
            # Another process may have added it since the look above.
            logger.debug("runs index: manifest_stamp not added: %s", exc)
    return _has_stamp_column(conn)


def _keep_stamps(
    conn: sqlite3.Connection, stamps: list[tuple[str, tuple[Any, ...]]]
) -> None:
    """Store the stamps of rows a pass read and found right, a few thousand at a time.

    Each only where the row still holds exactly the values read with that stamp: another
    process may have replaced it since. Losing them costs a read at the next start.
    """
    same = " AND ".join(f"{column} IS ?" for column in _COLUMNS.split(", "))
    try:
        for i in range(0, len(stamps), 5000):
            conn.executemany(
                f"UPDATE runs_cache SET manifest_stamp = ? WHERE {same}",
                [(stamp, *values) for stamp, values in stamps[i : i + 5000]],
            )
            conn.commit()
    except sqlite3.OperationalError as exc:
        conn.rollback()
        logger.debug("runs index: manifest stamps not stored: %s", exc)


def build_runs_index(
    capsule_dir: Path,
    conn: sqlite3.Connection,
    *,
    incremental: bool = True,
    trust_stamps: bool = False,
    index_content: bool = True,
    commit_each: bool = False,
) -> int:
    """Populate runs_cache from the capsule filesystem; return rows inserted.

    See :func:`index_runs`, which also reports run_id conflicts.
    """
    return index_runs(
        capsule_dir,
        conn,
        incremental=incremental,
        trust_stamps=trust_stamps,
        index_content=index_content,
        commit_each=commit_each,
    ).inserted


def index_runs(
    capsule_dir: Path,
    conn: sqlite3.Connection,
    *,
    incremental: bool = True,
    trust_stamps: bool = False,
    index_content: bool = True,
    commit_each: bool = False,
) -> RunsIndexResult:
    """Populate runs_cache from the capsule filesystem.

    When ``incremental=True`` (default), only capsule directories not yet
    in the cache are scanned — making subsequent calls O(new_runs).
    A capsule whose ``capsule.yaml`` is unreadable or not a mapping is skipped
    with a logged warning; it never stops the rest of the scan. One whose
    ``capsule.yaml`` is over the byte limit, or holds a value SQLite cannot
    store, is listed with status ``unreadable`` and no counts.

    One row per run_id, and the first capsule seen for it keeps the row: a
    later capsule whose ``capsule.yaml`` claims the same run_id is skipped,
    logged with both directory names, and counted in ``conflicts``. It used
    to replace the row, so any capsule could put itself behind another run's
    id in the dashboard. A row whose capsule no longer exists is taken over.
    One exception to "first seen": a capsule whose directory is named after
    the run_id takes the row from a holder whose directory is not, so the
    result does not depend on directory sort order or the index's history.

    With ``trust_stamps`` a full pass keeps the row of a capsule whose ``capsule.yaml``
    is, by its stamp, the file the row was made from (:mod:`._index_stamp`), and reads
    all others. Only the start of ``nova serve`` asks for that. A rebuild does not.

    Without ``index_content`` the text of the capsules is not added to the content
    index: for an index that is only read for its rows and then thrown away.

    With ``commit_each`` what each capsule changes is committed before the next one
    is read, so that other writers get in during a long scan. A scan that stops part
    way then keeps the rows it wrote.
    """
    import yaml  # noqa: PLC0415

    from novafabric.query.content_index import (  # noqa: PLC0415
        maybe_index_capsule,
        note_unreadable_capsule,
    )
    from novafabric.serve.capsule_loader import (  # noqa: PLC0415
        UNREADABLE_STATUS,
        discover_capsule_dirs,
        index_max_manifest_bytes,
        load_manifest_for_index,
    )

    # run_id -> the row's stored capsule_path. Resolved (a stat) only for a
    # run_id a scanned capsule claims, so an incremental poll stays O(new).
    owners: dict[str, object] = {
        str(r[0]): r[1]
        for r in conn.execute("SELECT run_id, capsule_path FROM runs_cache").fetchall()
    }
    existing: set[str] = set(owners) if incremental else set()

    # A poll neither adds the column nor needs it: it reads no indexed capsule again.
    stamping = _has_stamp_column(conn) if incremental else _add_stamp_column(conn)
    stamps: dict[str, str] = {}
    if stamping and not incremental:
        stamps = dict(
            conn.execute(
                "SELECT run_id, manifest_stamp FROM runs_cache WHERE manifest_stamp IS NOT NULL"
            ).fetchall()
        )
    # (capsule path, stamp) -> run_id of the row made from that file.
    kept: dict[tuple[object, str], str] = {}
    if trust_stamps:
        kept = {(owners.get(run_id), stamp): run_id for run_id, stamp in stamps.items()}
    root = os.path.realpath(capsule_dir)
    max_bytes = index_max_manifest_bytes()
    to_stamp: list[tuple[str, tuple[Any, ...]]] = []

    inserted = 0
    conflicts = 0

    def index_one(d: Path) -> None:
        nonlocal inserted, conflicts
        manifest_file = os.path.join(d, "capsule.yaml")
        if kept:
            # A listed capsule directory is never a link, so this is d.resolve().
            path = os.path.join(root, d.name)
            now = current_stamp(manifest_file)
            unread = kept.get((path, now)) if now else None
            # The row may have gone to another capsule earlier in this pass, and a file
            # over the limit is listed as unreadable: both are for the full read.
            if unread and owners[unread] == path and stamped_size(now or "") <= max_bytes:
                inserted += 1
                if index_content:
                    maybe_index_capsule(conn, d, unread)
                return
        # One unreadable capsule must not stop the index. Every caller (the
        # serve watcher's poll, the maintenance reindex, server startup) used
        # to get the exception, and the poll met the same capsule first on
        # every pass, so no capsule after it was ever listed. Skipped, and
        # named in the log; the capsule is still on disk for `nova verify`.
        read = StampedRead(manifest_file)
        try:
            m = load_manifest_for_index(d)
        except FileNotFoundError:
            return
        except (OSError, ValueError, RecursionError, yaml.YAMLError) as exc:
            # ValueError covers a capsule.yaml that is not UTF-8.
            logger.warning(
                "runs index: skipped capsule %s: capsule.yaml unreadable: %s", d.name, exc
            )
            if index_content:
                note_unreadable_capsule(conn, d)
            return
        if not isinstance(m, dict):
            logger.warning(
                "runs index: skipped capsule %s: capsule.yaml is a %s, not a mapping",
                d.name,
                type(m).__name__,
            )
            if index_content:
                note_unreadable_capsule(conn, d)
            return
        # A held capsule that changed while it was read: nothing of it is indexed. One that
        # was removed goes on to drop_if_capsule_gone, which takes an earlier row with it.
        if os.path.lexists(d):
            check_capsule_root_pins(operation="capsule ingest")
        unusable: list[str] = []
        # Text, as the column is TEXT: a YAML integer id is stored as text.
        named = manifest_run_id(m, d.name)
        if named is None:
            unusable.append("run_id")
        run_id = d.name if named is None else named
        # Not d.resolve(): that would follow a link put at the name since it was listed.
        here = Path(root) / d.name
        # True when this capsule replaces a row another (or a vanished) capsule held.
        moved = False
        if run_id in owners:
            # `here` is resolved and was just read, so a row that names it needs no lookup.
            holder = here if owners[run_id] == str(here) else _row_owner(owners[run_id])
            moved = holder != here
            if holder is not None and holder != here:
                conflicts += 1
                if d.name != run_id or holder.name == run_id:
                    _warn_conflict(run_id, holder.name, d.name)
                    return
                # This capsule's directory is named after the run_id and the
                # holder's is not: every in-tree writer names the directory
                # after the run, so this is the run's own capsule. It takes the
                # row back, else "first seen" would hand the row to whichever
                # claimant sorts first on a fresh index (or after the store
                # moved), and a directory named to sort first would win it.
                _warn_conflict(run_id, d.name, holder.name)
            elif incremental and run_id in existing and holder is not None:
                return  # this capsule's row is already there
        cmd = m.get("command", [])
        try:
            try:
                command_json = _command_json(cmd) if cmd else None
            except (TypeError, ValueError, RecursionError):
                command_json = None
                unusable.append("command_json")
            values: tuple[Any, ...] = (
                run_id,
                _stored_text(m.get("status")),
                _stored_text(stored_time(m.get("created_at"))),
                _stored_text(stored_time(m.get("finished_at"))),
                _stored_text(m.get("duration_ms")),
                _stored_text(m.get("exit_code")),
                stored_count(m.get("model_call_count", 0)),
                stored_count(m.get("tool_call_count", 0)),
                stored_count(m.get("mutating_tool_count", 0)),
                command_json,
                _stored_text(m.get("novafabric_version")),
                str(here),
            )
            unusable += _unusable_columns(values)
            if unusable:
                # Listed, so that the run does not vanish, with nothing read from it.
                logger.warning(
                    "runs index: capsule %s listed as unreadable: capsule.yaml has a value "
                    "the index cannot hold (%s)",
                    d.name,
                    ", ".join(unusable),
                )
                values = _unreadable_values(run_id, str(here))
            # Written only when it differs: the first write takes the registry's write
            # lock and the scan commits at its end, so a full pass over a store that did
            # not change would keep every other writer out for as long as it reads.
            stamp = read.stamp() if stamping and values[1] != UNREADABLE_STATUS else None
            if run_id not in owners or not _row_is(conn, values):
                conn.execute(
                    f"INSERT OR REPLACE INTO runs_cache ({_COLUMNS})"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    values,
                )
                stamps.pop(run_id, None)
            if stamp and stamps.get(run_id) != stamp:
                # After the scan, for the same reason.
                to_stamp.append((stamp, values))
        except (
            sqlite3.ProgrammingError,
            sqlite3.InterfaceError,
            OverflowError,
            TypeError,
            ValueError,
        ) as exc:
            # A directory whose own name SQLite cannot store.
            logger.warning("runs index: skipped capsule %s: %s", d.name, exc)
            return
        if drop_if_capsule_gone(conn, run_id, d):
            return
        owners[run_id] = str(here)
        inserted += 1
        # An earlier release listed some of these under the printed value, and
        # that row would stay: its capsule is still there, so no prune takes it.
        stale: list[str] = []
        if named is None:
            stale = [r for r, p in owners.items() if p == str(here) and r != run_id]
        elif "run_id" in m and m["run_id"] in (None, ""):
            printed = str(m["run_id"])  # looked up, not searched for: O(1) per capsule
            if printed != run_id and owners.get(printed) == str(here):
                stale = [printed]
        for old in stale:
            conn.execute("DELETE FROM runs_cache WHERE run_id = ?", (old,))
            del owners[old]
            _forget_content(conn, old)
        # ADR-0204 (experimental): content-index the redacted capsule text.
        # Fail-open — never blocks runs_cache population.
        if moved:
            # The run's content rows were extracted from the previous holder, and
            # maybe_index_capsule skips a run whose index state is current, so
            # without this the run's search results would stay the old capsule's
            # text under the new holder's row.
            _forget_content(conn, run_id)
        if index_content:
            maybe_index_capsule(conn, d, run_id)

    for d in discover_capsule_dirs(capsule_dir):
        # O(new) invariant (ADR-0206): an already-indexed capsule dir is
        # skipped *before* its manifest is parsed. Dir name == run_id for
        # every in-tree writer; the post-parse check below still covers the
        # exotic mismatch case. A row for this name held by a capsule in a
        # directory of another name is not this capsule's: parse it, so the
        # run's own capsule can take the row back (below). A string compare,
        # no stat, so a steady-state poll stays O(new).
        if incremental and d.name in existing and _held_under_name(owners[d.name], d.name):
            continue
        try:
            with capsule_roots_held(d):
                index_one(d)
        except CapsuleRootChangedError as exc:
            logger.warning("runs index: skipped capsule %s: %s", d.name, exc)
        if commit_each and conn.in_transaction:
            began = time.monotonic()
            conn.commit()
            # As long again without the lock: a writer that is waiting only looks
            # now and then, and would miss a gap as short as the next read.
            time.sleep(time.monotonic() - began)
    conn.commit()
    if to_stamp:
        _keep_stamps(conn, to_stamp)
    return RunsIndexResult(inserted=inserted, conflicts=conflicts)


def _text_matches(run_id: object, command_json: object, needle: str) -> int:
    """Whether *needle* is in the run_id or the space-joined command, ignoring case.

    Decoded here rather than matched with ``LIKE`` on the stored JSON text, which
    escapes quotes and non-ASCII characters, separates tokens with ``", "`` (so a
    phrase never matched) and reads ``%`` / ``_`` in the needle as wildcards. It is
    the same rule the capsule scan applies when there is no index.
    """
    if isinstance(run_id, str) and needle in run_id.lower():
        return 1
    if not isinstance(command_json, str):
        return 0
    return int(needle in _command_text(command_json).lower())


def command_list(command: Any) -> list[str]:
    """A manifest's ``command`` as a run summary answers it: always a list of words.

    A hand-written or imported manifest may hold a text, a number or a mapping there,
    and every reader of a summary joins or indexes it.
    """
    if command is None:
        return []
    if isinstance(command, list):
        return [str(token) for token in command]
    return [str(command)]


def _command_text(command_json: str) -> str:
    try:
        command = json.loads(command_json)
    except (ValueError, RecursionError):
        return command_json
    return " ".join(command_list(command))


def query_runs(
    conn: sqlite3.Connection,
    *,
    limit: int = 100,
    offset: int = 0,
    since: str | None = None,
    until: str | None = None,
    status: str | None = None,
    q: str | None = None,
    after: tuple[str | None, str] | None = None,
    agent: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Return (page, total_count) from the index. The page is :func:`query_runs_page`'s.

    ``total_count`` counts every row the filters match, on every page: ``after``
    and ``offset`` choose the page and never change it. Counting reads every match,
    so a caller with no use for the total asks for the page alone.
    """
    page = query_runs_page(
        conn, limit=limit, offset=offset, since=since, until=until, status=status, q=q,
        after=after, agent=agent,
    )
    if after is None and len(page) < limit and (page or offset == 0):
        # The matches ended on this page. A search for text few runs hold compares
        # every command once here, and would once more in a count.
        return page, offset + len(page)
    where, params = _run_filters(conn, since, until, status, q, agent)
    total = conn.execute(f"SELECT COUNT(*) FROM runs_cache WHERE {where}", params).fetchone()[0]
    return page, total


def query_runs_page(
    conn: sqlite3.Connection,
    *,
    limit: int = 100,
    offset: int = 0,
    since: str | None = None,
    until: str | None = None,
    status: str | None = None,
    q: str | None = None,
    after: tuple[str | None, str] | None = None,
    agent: str | None = None,
) -> list[dict[str, Any]]:
    """Return one page of runs from the index: newest first, undated runs last.

    ``q`` matches the run_id or the command, ``agent`` the command only: a literal
    substring, ignoring case.

    Filters are applied at the SQL layer so only matching rows are read.
    Returns empty lists when the cache is unpopulated (caller must fall back).

    ``after`` enables keyset (cursor) pagination: only rows strictly after
    the ``(created_at, run_id)`` position in the DESC sort order are
    returned, and ``offset`` is ignored. O(page) instead of O(offset).
    Rows with NULL ``created_at`` sort last under ``created_at DESC``
    (SQLite NULLS-first-ASC ⇒ NULLS-last-DESC); an ``after`` whose
    ``created_at`` element is None seeks within that tail by ``run_id``
    alone (ADR-0206 D1 / spec "NULL ordering").
    """
    where, params = _run_filters(conn, since, until, status, q, agent)

    def fetch(seek: str, seek_params: list[Any], limit: int, offset: int = 0) -> list[Any]:
        with reading_stored_text("a run in the runs index"):
            return conn.execute(
                f"SELECT {_COLUMNS} FROM runs_cache WHERE {where}{seek}"
                " ORDER BY created_at DESC, run_id DESC LIMIT ? OFFSET ?",
                [*params, *seek_params, limit, offset],
            ).fetchall()

    if after is None:
        rows = fetch("", [], limit, offset)
    else:
        # The dated runs older than the cursor, then the undated ones, as two
        # statements: "older OR undated" in one makes SQLite walk the index from the
        # newest run, or read and sort every older run, for each page.
        created_at, run_id = after
        rows = []
        tail, tail_params = " AND created_at IS NULL", list[Any]()
        if created_at is None:
            tail, tail_params = f"{tail} AND run_id < ?", [run_id]
        else:
            rows = fetch(" AND (created_at, run_id) < (?, ?)", [created_at, run_id], limit)
        if len(rows) < limit:
            rows += fetch(tail, tail_params, limit - len(rows))
    return [_row_summary(row) for row in rows]


def check_rows(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
    status: str | None = None,
    agent: str | None = None,
) -> None:
    """Raise ``StoredRecordError`` when :func:`query_runs_page` would, for a run the filters match.

    For a caller that sends its answer page by page, and cannot refuse once it has started. Every
    row is read as a page reads it: SQLite's ``json_valid`` takes texts that Python does not.
    """
    where, params = _run_filters(conn, since, until, status, None, agent)
    with reading_stored_text("a run in the runs index"):
        for row in conn.execute(f"SELECT {_COLUMNS} FROM runs_cache WHERE {where}", params):
            _row_summary(row)


def _row_summary(row: sqlite3.Row) -> dict[str, Any]:
    """The summary a row holds. ``StoredRecordError`` when its command is not JSON or its
    path cannot be one."""
    d = dict(row)
    cmd = d.pop("command_json", None)
    for name in ("model_call_count", "tool_call_count", "mutating_tool_count"):
        d[name] = stored_count(d.get(name))
    # A row an earlier release wrote can hold bytes, which no answer carries.
    d = {name: encodable(v) if isinstance(v, bytes) else v for name, v in d.items()}
    with reading_stored_record("a run in the runs index", d.get("run_id")):
        d["command"] = command_list(encodable(json.loads(cmd))) if cmd else []
        if "\0" in str(d.get("capsule_path")):
            raise ValueError("the stored path holds a NUL, so no file can have it")
    return d


def _run_filters(
    conn: sqlite3.Connection,
    since: str | None,
    until: str | None,
    status: str | None,
    q: str | None,
    agent: str | None,
) -> tuple[str, list[Any]]:
    """The ``WHERE`` text of the list filters and its parameters."""
    where_parts = ["1=1"]
    params: list[Any] = []
    if since:
        where_parts.append("created_at >= ?")
        params.append(lower_bound(since))
    if until:
        # An empty date is no date: NULL already fails the comparison.
        where_parts.append("created_at > '' AND created_at <= ?")
        params.append(upper_bound(until))
    if status and status != "all":
        where_parts.append("status = ?")
        params.append(status)
    if q or agent:
        conn.create_function("nf_text_matches", 3, _text_matches, deterministic=True)
    if q:
        where_parts.append("nf_text_matches(run_id, command_json, ?)")
        params.append(q.lower())
    if agent:
        # Run-history report filter. SQL-side so keyset pages stay full-sized.
        where_parts.append("nf_text_matches(NULL, command_json, ?)")
        params.append(agent.lower())
    return " AND ".join(where_parts), params


def _window_where(
    since: str | None, until: str | None
) -> tuple[str, list[Any]]:
    """Build the shared created_at window predicate.

    A bare ``until`` date covers its whole day; a time, with or without an
    offset, is an inclusive UTC instant. The date prefix is compared first so the
    day index still serves the query.
    """
    where = ["created_at IS NOT NULL"]
    params: list[Any] = []
    if since:
        where.append("created_at >= ?")
        params.append(lower_bound(since))
    if until:
        last = upper_bound(until)
        where.append("created_at > ''")
        where.append("substr(created_at, 1, 10) <= ?")
        params.append(last[:10])
        if "T" in last:
            where.append("created_at <= ?")
            params.append(last)
    return " AND ".join(where), params


def capsule_paths_in_window(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
) -> list[str]:
    """Capsule paths of the runs an aggregate over this window sums, newest first."""
    where_sql, params = _window_where(since, until)
    rows = conn.execute(
        f"""
        SELECT capsule_path FROM runs_cache
        WHERE {where_sql} AND capsule_path IS NOT NULL
        ORDER BY created_at DESC, run_id DESC
        """,
        params,
    ).fetchall()
    return [str(r[0]) for r in rows]


#: The agent a run is billed to: the first command token.
_AGENT_SQL = "COALESCE(json_extract(command_json, '$[0]'), '(unknown)')"


def capsule_groups_in_window(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
) -> list[tuple[str, str, str]]:
    """(capsule_path, agent, created_at) of the runs a grouped report sums, newest first."""
    where_sql, params = _window_where(since, until)
    rows = conn.execute(
        f"""
        SELECT capsule_path, {_AGENT_SQL} AS agent, created_at FROM runs_cache
        WHERE {where_sql} AND capsule_path IS NOT NULL
        ORDER BY created_at DESC, run_id DESC
        """,
        params,
    ).fetchall()
    return [(str(r[0]), r[1], str(r[2])) for r in rows]


def aggregate_runs_daily(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
    failed_predicate: str = "status IS NOT NULL AND status != 'success'",
) -> list[dict[str, Any]]:
    """Day-bucketed run aggregates straight from SQL (ADR-0199 rule 1).

    One indexed GROUP BY over the ``substr(created_at, 1, 10)`` expression
    index; never materializes row lists.
    """
    where_sql, params = _window_where(since, until)
    rows = conn.execute(
        f"""
        SELECT substr(created_at, 1, 10) AS bucket,
               COUNT(*) AS run_count,
               SUM(CASE WHEN {failed_predicate} THEN 1 ELSE 0 END) AS failed_count,
               SUM(COALESCE({MODEL_COUNT_SQL}, 0)) AS model_call_count,
               SUM(COALESCE({TOOL_COUNT_SQL}, 0)) AS tool_call_count,
               SUM({MISSING_COUNTS_SQL}) AS {MISSING_COUNTS_FIELD},
               MAX(duration_ms) AS duration_ms_max
        FROM runs_cache
        WHERE {where_sql}
        GROUP BY bucket
        ORDER BY bucket
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def durations_by_bucket(
    conn: sqlite3.Connection,
    *,
    prefix_len: int = 10,
    since: str | None = None,
    until: str | None = None,
) -> list[tuple[str, float]]:
    """(bucket, duration_ms) pairs ordered by bucket then duration.

    Feeds percentile computation; bounded by the requested window.
    """
    where_sql, params = _window_where(since, until)
    rows = conn.execute(
        f"""
        SELECT substr(created_at, 1, ?) AS bucket, duration_ms
        FROM runs_cache
        WHERE {where_sql} AND duration_ms IS NOT NULL
        ORDER BY bucket, duration_ms
        """,
        [prefix_len, *params],
    ).fetchall()
    with reading_stored_record("a run in the runs index"):
        return [(r[0], float(r[1])) for r in rows]


def aggregate_runs_windowed(
    conn: sqlite3.Connection,
    *,
    prefix_len: int = 10,
    since: str | None = None,
    until: str | None = None,
) -> list[dict[str, Any]]:
    """Window-bucketed success/failure counts for the throughput report.

    ``prefix_len`` selects the window: 13 = hour, 10 = day, 7 = week-ish
    (year-month), matching the report builder's historical prefixes.
    """
    where_sql, params = _window_where(since, until)
    rows = conn.execute(
        f"""
        SELECT substr(created_at, 1, ?) AS window,
               COUNT(*) AS runs,
               SUM(CASE WHEN {_SUCCESS_SQL} THEN 1 ELSE 0 END) AS successes
        FROM runs_cache
        WHERE {where_sql}
        GROUP BY window
        ORDER BY window
        """,
        [prefix_len, *params],
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["failures"] = d["runs"] - (d["successes"] or 0)
        d["successes"] = d["successes"] or 0
        out.append(d)
    return out


def aggregate_runs_by_agent(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
) -> list[dict[str, Any]]:
    """Per-agent (first command token) totals for the cost-burn report.

    Uses the built-in JSON1 ``json_extract`` to read the first element of the
    stored ``command_json`` array in SQL; NULL/empty commands group under
    ``(unknown)``.
    """
    where_sql, params = _window_where(since, until)
    rows = conn.execute(
        f"""
        SELECT {_AGENT_SQL} AS agent,
               COUNT(*) AS runs,
               SUM(COALESCE({MODEL_COUNT_SQL}, 0)) AS model_calls,
               SUM(COALESCE({TOOL_COUNT_SQL}, 0)) AS tool_calls,
               SUM({MISSING_COUNTS_SQL}) AS {MISSING_COUNTS_FIELD}
        FROM runs_cache
        WHERE {where_sql}
        GROUP BY agent
        ORDER BY runs DESC
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def runs_totals(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
) -> dict[str, int]:
    """One-row whole-window totals for the executive-summary report."""
    where_sql, params = _window_where(since, until)
    row = conn.execute(
        f"""
        SELECT COUNT(*) AS total_runs,
               SUM(CASE WHEN {_SUCCESS_SQL} THEN 1 ELSE 0 END) AS successes,
               SUM(COALESCE({MODEL_COUNT_SQL}, 0)) AS model_calls,
               SUM(COALESCE({TOOL_COUNT_SQL}, 0)) AS tool_calls,
               SUM({MISSING_COUNTS_SQL}) AS {MISSING_COUNTS_FIELD}
        FROM runs_cache
        WHERE {where_sql}
        """,
        params,
    ).fetchone()
    total = int(row[0] or 0)
    successes = int(row[1] or 0)
    totals = {
        "total_runs": total,
        "successes": successes,
        "failures": total - successes,
        "model_calls": int(row[2] or 0),
        "tool_calls": int(row[3] or 0),
    }
    if row[4]:
        totals[MISSING_COUNTS_FIELD] = int(row[4])
    return totals


def get_run_summary(
    conn: sqlite3.Connection, run_id: str
) -> dict[str, Any] | None:
    """Return the cached summary for a single run, or ``None`` if absent.

    Used by the run-detail endpoint to degrade gracefully when a capsule
    directory is missing on disk but the run's metadata is still indexed.
    """
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM runs_cache WHERE run_id = ?", (run_id,)
    ).fetchone()
    if row is None:
        return None
    return _row_summary(row)


def count_cached_runs(conn: sqlite3.Connection) -> int:
    """Return total rows in runs_cache. Zero means the cache is unpopulated."""
    return int(conn.execute("SELECT COUNT(*) FROM runs_cache").fetchone()[0])


def has_cached_runs(conn: sqlite3.Connection) -> bool:
    """Whether the cache is populated, without counting it."""
    return conn.execute("SELECT 1 FROM runs_cache LIMIT 1").fetchone() is not None


def prune_gone_runs_under(conn: sqlite3.Connection, capsule_dir: Path) -> set[str]:
    """Delete the rows of capsules that are gone from *capsule_dir*; their run ids.

    Only rows of *capsule_dir* itself: the registry may list other stores, and
    nothing here says that one of those is mounted. Nothing is deleted when
    *capsule_dir* cannot be listed. Each row is committed by itself, as
    ``index_runs(commit_each=True)`` does, so that other writers get in.
    """
    root = os.path.realpath(capsule_dir)
    try:
        with os.scandir(root):
            pass
    except OSError:
        return set()
    gone: list[tuple[str, str]] = []
    for run_id, capsule_path in conn.execute(
        "SELECT run_id, capsule_path FROM runs_cache WHERE capsule_path IS NOT NULL"
    ).fetchall():
        try:
            # A relative path would be read against this command's directory.
            if not os.path.isabs(capsule_path):
                continue
            if os.path.realpath(os.path.dirname(capsule_path)) != root:
                continue
            os.lstat(capsule_path)
        except FileNotFoundError:
            gone.append((run_id, capsule_path))
        except (OSError, TypeError, ValueError):
            continue  # not known to be gone
    conn.execute("PRAGMA secure_delete=ON")
    for row in gone:
        # By path too: the row may have gone to another capsule since it was read.
        conn.execute("DELETE FROM runs_cache WHERE run_id = ? AND capsule_path = ?", row)
        began = time.monotonic()
        conn.commit()
        time.sleep(time.monotonic() - began)
    return {run_id for run_id, _ in gone}


def prune_orphaned_runs(conn: sqlite3.Connection) -> int:
    """Delete cache rows whose capsule directory no longer exists.

    The cache is a *derived* index: a row whose capsule is gone is not
    evidence of anything, it is a dangling pointer — the dashboard lists it
    and every drill-in (inspect, trust-radar, replay) 404s. Rebuilds are
    additive by design, so orphans accumulate whenever capsules move or a
    registry is pointed at a different store.

    Conservative on purpose: a row with **no** ``capsule_path`` is kept (we
    cannot prove it is orphaned), and only a directory that is genuinely
    absent counts. Returns the number of rows deleted.
    """
    orphans: list[str] = []
    for run_id, capsule_path in conn.execute(
        "SELECT run_id, capsule_path FROM runs_cache WHERE capsule_path IS NOT NULL"
    ).fetchall():
        if not capsule_path:
            continue  # unknown location — never assume it is missing
        if not Path(capsule_path).is_dir():
            orphans.append(run_id)
    for run_id in orphans:
        conn.execute("DELETE FROM runs_cache WHERE run_id = ?", (run_id,))
    if orphans:
        conn.commit()
        # The content index is derived from the same capsule. Left behind, its
        # current state row would make a later capsule with this run_id skip
        # indexing, and search would keep returning the vanished capsule's text.
        for run_id in orphans:
            _forget_content(conn, run_id)
    return len(orphans)
