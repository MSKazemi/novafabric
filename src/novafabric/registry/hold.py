"""One idle connection to the registry, held open while a server runs.

In WAL mode the first connection creates the ``-shm`` file and the last one deletes it. On
a full volume it cannot be created, so not even a read opens the database: every API key is
refused and the readiness probe fails. While one connection stays open the file exists and
the others share it.

It is also never the last one to close, and only that one folds ``-wal`` into the database.
Left alone, recent commits would stay out of ``registry.db`` for as long as the server
runs: a copy of the file misses them, and a saved file put back in its place is undone,
because SQLite reads the old WAL over it. The hold therefore does two more things, on a
thread of its own:

* once the registry is idle it empties the WAL into the database;
* when ``registry.db`` was replaced or removed it logs an error and lets the old file go.
  SQLite cannot make that safe under a running server: it only narrows the damage.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from novafabric.registry.store import get_connection, get_db_path

logger = logging.getLogger(__name__)

#: Seconds between two looks. The WAL is emptied when it did not change in between.
POLL_S = 1.0
#: Seconds before another try after a checkpoint that failed, on a full volume say.
RETRY_S = 30.0
#: Longest wait for the first open, and for the thread at shutdown.
_WAIT_S = 10.0


class _File(NamedTuple):
    device: int
    inode: int
    size: int
    mtime_ns: int


def _look(path: str) -> _File | None:
    """What is at *path*, None when nothing is. Another ``OSError`` is raised."""
    try:
        found = os.stat(path)
    except FileNotFoundError:
        return None
    return _File(found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns)


class _Hold:
    """The connection and what was last seen of its files. Used by one thread only."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._conn: sqlite3.Connection | None = None
        self._held: _File | None = None
        self._seen: _File | None = None
        self._wal_seen: _File | None = None
        self._retry_at = 0.0
        self._said = ""

    def open(self) -> None:
        """Hold the registry if there is one. An absent one is left alone."""
        self._held = _look(str(self._path))
        if self._held is None or not self._held.size:
            return
        conn = get_connection(self._path)
        try:
            conn.execute("PRAGMA schema_version").fetchone()  # the open itself is lazy
            # Never wait for a lock: whoever holds it goes first.
            conn.execute("PRAGMA busy_timeout = 0")
        except BaseException:
            conn.close()
            raise
        self._conn = conn
        now, wal, steady = self._files()
        self._seen, self._wal_seen = (now, wal) if steady else (None, None)

    def close(self) -> None:
        # SQLite folds the WAL into the file here, but not into another one: it checks
        # that the path still names the file this connection opened.
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def look(self, *, closing: bool = False) -> None:
        """Empty an idle WAL, and let go of a registry file that was replaced."""
        now, wal, steady = self._files()
        if self._conn is None:
            # Not before it stood still: it may be a copy in progress.
            if now is not None and now == self._seen and not closing:
                self.open()
                return
        elif now is None or self._held is None or now[:2] != self._held[:2]:
            self._let_go("removed" if now is None else "replaced")
        elif wal is not None and wal.size:
            if not closing and wal == self._wal_seen and time.monotonic() >= self._retry_at:
                self._empty_wal(self._conn)
                now, wal, steady = self._files()
        elif steady and self._seen is not None and wal == self._wal_seen and now != self._seen:
            # SQLite writes the database only while the WAL has content, so this was not
            # SQLite. Its shared memory still describes the old file: a larger one reads
            # as damaged, and after a write into a smaller one no checkpoint works.
            self._let_go("written over")
        self._seen, self._wal_seen = (now, wal) if steady else (None, None)

    def _files(self) -> tuple[_File | None, _File | None, bool]:
        """The database, its WAL, and whether both were seen in one state."""
        wal_path = f"{os.path.realpath(self._path)}-wal"
        wal = _look(wal_path)
        now = _look(str(self._path))
        return now, wal, _look(wal_path) == wal

    def _let_go(self, what: str) -> None:
        logger.error(
            "the registry %s was %s while this server runs: changes made since the file "
            "was saved can come back or damage it. Stop the server, delete %s-wal and "
            "%s-shm if they are still there, put the file in place again and start the "
            "server. `nova backup create` copies a registry in use.",
            self._path, what, self._path.name, self._path.name,
        )  # fmt: skip
        self.close()

    def _empty_wal(self, conn: sqlite3.Connection) -> None:
        try:
            # PASSIVE copies without the write lock; TRUNCATE then holds it for a moment.
            # Either gives up at once when a reader or a writer is in the way.
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.Error as exc:
            self._retry_at = time.monotonic() + RETRY_S
            logger.debug("the registry WAL was not emptied: %s", exc)

    def run(self, ready: threading.Event, stop: threading.Event) -> None:
        self._try(self.open)
        ready.set()
        while not stop.wait(POLL_S):
            self._try(self.look)
        self._try(lambda: self.look(closing=True))
        self._try(self.close)

    def _try(self, step: Callable[[], None]) -> None:
        """Requests report an unusable registry; here it is said once, and tried again."""
        try:
            step()
        except Exception as exc:  # noqa: BLE001 — the thread must outlive any of them
            if str(exc) != self._said:
                self._said = str(exc)
                logger.warning("the registry is not held open: %s", exc)


@contextmanager
def registry_held_open(db_path: Path | None = None) -> Iterator[None]:
    """Hold the registry open while the block runs. A failure here never stops it.

    The connection holds no transaction, so it blocks neither a writer nor a checkpoint. A
    registry that does not exist yet is never created, and held once it is there.
    """
    ready, stop = threading.Event(), threading.Event()
    hold = _Hold(db_path or get_db_path())
    thread = threading.Thread(
        target=hold.run, args=(ready, stop), name="nova-registry-hold", daemon=True
    )
    thread.start()
    ready.wait(_WAIT_S)
    try:
        yield
    finally:
        stop.set()
        thread.join(_WAIT_S)
