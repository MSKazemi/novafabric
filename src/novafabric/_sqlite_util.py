"""Shared SQLite connection helper.

Every ``sqlite3.connect`` in the codebase should go through :func:`connect_sqlite`
so the ``busy_timeout`` pragma cannot be forgotten. Without it, a connection
opened ``check_same_thread=False`` and shared across threads (or two processes on
one WAL database) receives an immediate ``sqlite3.OperationalError: database is
locked`` the instant a writer holds the lock, instead of waiting. A busy timeout
turns that transient contention into a short wait — the correct behaviour for a
local-first store under concurrent access.

:func:`connect_sqlite` deliberately sets ONLY ``busy_timeout``. Journal mode
(``WAL``) and ``synchronous`` remain each store's own decision, so adopting this
helper is a minimal, behaviour-preserving change. A store that wants WAL should
call :func:`ensure_wal` rather than issuing the pragma itself — see its docstring
for why the unconditional form is a defect.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

from novafabric._paths import looks_like_url

_T = TypeVar("_T")

logger = logging.getLogger(__name__)

DEFAULT_BUSY_TIMEOUT_MS = 5000

#: Attempts to put a cold database into WAL. Only connections racing to open a
#: database that is not yet in WAL ever retry, so this is a cold-start bound,
#: not a per-call one.
#:
#: This budget is headroom, not a measured requirement. Across 360 eight-thread
#: cold races (lease, jobs and nonce, instrumented to record the attempt index
#: that succeeded) **no connection ever needed a second attempt**: a loser's own
#: ``PRAGMA journal_mode=WAL`` reports back the WAL the winner just established,
#: so it returns on attempt 0. The retries exist for a slower or busier machine
#: than the one this was measured on.
WAL_ATTEMPTS = 12
#: Exponential backoff base, capped by :data:`WAL_BACKOFF_MAX_S`. The full
#: schedule spans ~2.3s and is bounded.
WAL_BACKOFF_S = 0.02
WAL_BACKOFF_MAX_S = 0.25


def refuse_database_in_sealed_capsule(db_path: str | Path) -> None:
    """Refuse to open for writing a database that lies inside a sealed capsule.

    Call it before anything is created, the parent directory included. Paths come from
    ``NOVAFABRIC_*`` variables, options and library arguments alike; ``:memory:`` and
    ``file:`` URIs name no file of ours.

    Raises:
        SealedCapsuleError: the database would add to a sealed capsule, or write into
            a file its seal covers.
    """
    text = str(db_path)
    if not text or text.startswith((":memory:", "file:")):
        return
    from novafabric.capsule._manifest_write import (  # noqa: PLC0415 -- import cycle
        SealedCapsuleError,
        sealed_capsule_containing,
    )

    capsule = sealed_capsule_containing(Path(text))
    if capsule is not None:
        raise SealedCapsuleError(
            f"the database {text} is inside the sealed capsule {capsule}; writing it "
            "would break the seal. Nothing was written. Use a path outside every "
            "capsule (check the option or environment variable that names it)."
        )


class DatabaseUnusableError(sqlite3.OperationalError):
    """The database file cannot be opened. The message names the file.

    SQLite says only "unable to open database file", which does not tell the reader
    what to change.
    """


@contextmanager
def naming_database(db_path: str | Path) -> Iterator[None]:
    """Turn SQLite's "cannot open or write" errors into :class:`DatabaseUnusableError`."""
    try:
        yield
    except sqlite3.OperationalError as exc:
        if not is_unusable_database(exc):
            raise
        shown = "(a URL, not shown: it may hold a password)"
        if not looks_like_url(db_path):
            shown = str(db_path)
        raise DatabaseUnusableError(
            f"cannot use the database {shown}: {exc}. Check that its folder exists and "
            "that you may write to it."
        ) from exc


def is_unusable_database(exc: sqlite3.OperationalError) -> bool:
    """Whether *exc* says the file cannot be opened or written (not that it is busy)."""
    text = str(exc)
    return "unable to open database file" in text or "readonly database" in text


def is_damaged_database(exc: sqlite3.DatabaseError) -> bool:
    """Whether *exc* says the file's content is not a usable SQLite database."""
    text = str(exc)
    return "file is not a database" in text or "disk image is malformed" in text


def is_mismatched_database(exc: sqlite3.OperationalError) -> bool:
    """Whether *exc* says the database holds other tables than the query expects.

    A file of another application, or of another release, at the database's path.
    """
    return str(exc).startswith(("no such table:", "no such column:"))


def database_is_absent(db_path: Path) -> bool:
    """Whether *db_path* does not exist, so that a read has nothing to open.

    Raises:
        OSError: it cannot be told (a file where a folder is needed, no permission).
            Answering "absent" would report an unusable home as an empty one.
    """
    try:
        db_path.stat()
    except FileNotFoundError:
        return True
    return False


def read_database(db_path: Path, query: Callable[[sqlite3.Connection], _T]) -> _T:
    """Run *query* on *db_path*; inside a sealed capsule, without writing anything.

    A read-write open of a WAL database makes side files beside it, even for one
    ``SELECT``. Elsewhere the ordinary open is kept.
    """
    from novafabric.capsule._manifest_write import (  # noqa: PLC0415 -- import cycle
        sealed_capsule_containing,
    )

    if sealed_capsule_containing(db_path) is not None:
        from novafabric._sqlite_snapshot import read_without_writing  # noqa: PLC0415

        return read_without_writing(db_path, query)
    conn = sqlite3.connect(str(db_path))
    try:
        return query(conn)
    finally:
        conn.close()


def connect_sqlite(
    db_path: str | Path,
    *,
    check_same_thread: bool = True,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> sqlite3.Connection:
    """Open a SQLite connection with ``busy_timeout`` and ``secure_delete`` set.

    ``secure_delete`` zeroes what a write frees, so less deleted text stays in the
    file; copies SQLite made while moving rows can remain. It covers only the
    connections that have it, so every writer sets it.

    Args mirror ``sqlite3.connect`` for the options we use; callers remain free
    to set journal mode / synchronous afterwards.
    """
    refuse_database_in_sealed_capsule(db_path)
    with naming_database(db_path):
        conn = sqlite3.connect(str(db_path), check_same_thread=check_same_thread)
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    conn.execute("PRAGMA secure_delete=ON")
    return conn


def add_column_if_missing(
    conn: sqlite3.Connection, table: str, column: str, declaration: str
) -> None:
    """``ALTER TABLE ADD COLUMN`` that accepts a concurrent opener winning.

    Reading ``PRAGMA table_info`` and then altering is a check-then-write: two
    processes upgrading one database both see the column missing, and the second
    ``ALTER`` raises ``duplicate column name``. The column is there, which is all
    the caller wanted. Every other failure propagates.

    The arguments are identifiers from the calling module, never input.
    """
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
    except sqlite3.OperationalError as exc:
        if "duplicate column name" not in str(exc):
            raise


def ensure_wal(
    conn: sqlite3.Connection, *, what: str = "database", required: bool = True
) -> None:
    """Put *conn*'s database into WAL, tolerating a concurrent cold start.

    ``PRAGMA journal_mode=WAL`` is a **write** that needs a brief exclusive lock,
    and SQLite does **not** apply the connection's busy timeout to a journal-mode
    change — it returns ``SQLITE_BUSY`` immediately. Issuing it unconditionally on
    every connect therefore makes concurrent opens of one file raise
    ``OperationalError: database is locked``. Setting ``busy_timeout`` first does
    not help; several stores did exactly that and were still exposed.

    The window is the **cold start**, and that is measured, not assumed. Eight
    threads opening one database with the unconditional pragma (``busy_timeout``
    set first, which is what several stores did), 500 trials per arm:

    ==========================  =========================
    database not yet in WAL     25/500 trials failed
    database already in WAL      0/500 trials failed
    ==========================  =========================

    The rate is load-dependent, so treat it as "reliably reproducible", not as a
    constant: what matters is that the cold arm fails and the warm arm does not.

    Journal mode is a persistent property of the *file*, so once any connection
    has established WAL the rest write nothing. That is why this surfaced as a
    test flake — the suite creates thousands of fresh databases — rather than as
    a production incident, and it is why reading the mode before writing it is
    the whole fix.

    The retry's exit condition is the **invariant** ("the database is in WAL"),
    not "my statement succeeded", so a thread that loses the race is satisfied by
    the winner's work instead of failing.

    Falling back to the default journal mode is never silent: if WAL cannot be
    established the ``OperationalError`` propagates, because callers that expect
    concurrent readers must not silently get a mode that does not allow them.

    With ``required=False``, a database whose filesystem refuses WAL (SQLite
    answers with the old mode, without an error) is used in that mode after a
    warning: a store on a shared filesystem must not stop the user's workload.
    ``database is locked`` is still retried, and still raises if it persists.
    """
    last_error: sqlite3.OperationalError | None = None
    for attempt in range(WAL_ATTEMPTS):
        try:
            # The READ needs a shared lock and can itself return SQLITE_BUSY
            # while another connection is mid journal-mode change, so it belongs
            # inside the retry too.
            row = conn.execute("PRAGMA journal_mode").fetchone()
            # An in-memory database reports "memory" and can have no WAL.
            if row is not None and str(row[0]).lower() in ("wal", "memory"):
                return
            # ``PRAGMA journal_mode=WAL`` does NOT raise when it cannot switch.
            # It returns the journal mode that is still in effect, so the result
            # must be inspected. An earlier version of this helper trusted the
            # absence of an exception, spun through its whole retry budget
            # without ever sleeping (the backoff lived only in the except
            # branch), and then failed on an unprotected read below.
            row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            conn.commit()
            if row is not None and str(row[0]).lower() == "wal":
                return
            if row is not None and not required:
                logger.warning(
                    "%s: WAL mode refused, continuing in %s journal mode", what, row[0]
                )
                return
        except sqlite3.OperationalError as exc:
            last_error = exc
        if attempt < WAL_ATTEMPTS - 1:
            # Drop any lock this connection holds before backing off, so the
            # retries do not block each other in lockstep. Defensive only: the
            # races measured above never reached a second attempt, so nothing
            # here is exercised by them.
            conn.rollback()
            time.sleep(min(WAL_BACKOFF_S * (2**attempt), WAL_BACKOFF_MAX_S))
    if last_error is not None:
        raise last_error
    raise sqlite3.OperationalError(f"could not put the {what} into WAL mode")
