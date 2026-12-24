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
* when ``registry.db`` or a file beside it was replaced or removed it logs an error and
  lets go until the server is started again. It never folds the old WAL in then: that would
  write old pages over a restored file. SQLite cannot make such a change safe under a
  running server: this only narrows the damage.

No code in the server process may open and close ``registry.db`` as a plain file: POSIX
drops every lock a process has on a file when it closes any descriptor of it, the locks
of this connection included.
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
        self._sides: list[tuple[int, int] | None] = []
        self._gone = False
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
            # Closing the last connection folds the WAL it opened into the database and
            # deletes whatever is at ``-wal``. Only close() may allow that, after a look.
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        except BaseException:
            conn.close()
            raise
        self._conn = conn
        self._sides = self._side_files()
        now, wal, steady = self._files()
        self._seen, self._wal_seen = (now, wal) if steady else (None, None)

    def close(self) -> None:
        """Close, and leave one whole file when every file is still the one opened."""
        if self._conn is None:
            return
        conn, self._conn = self._conn, None
        try:
            now = _look(str(self._path))
            if now and self._held and now[:2] == self._held[:2] and self._is_whole():
                conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, False)
        finally:
            conn.close()

    def look(self, *, closing: bool = False) -> None:
        """Empty an idle WAL, and let go of a registry file that was replaced."""
        if self._gone:
            return
        now, wal, steady = self._files()
        if self._conn is None:
            # Not before it stood still: it may be a copy in progress.
            if now is not None and now == self._seen and not closing:
                self.open()
                return
        elif now is None or self._held is None or now[:2] != self._held[:2]:
            self._say("removed" if now is None else "replaced")
            self._let_go()
        elif not self._is_whole():
            # New connections may already use new ones, so no advice to delete those.
            logger.error(
                "the -wal or -shm file of the registry %s was removed or replaced while this "
                "server runs: changes that were only in it are lost. Restart the server. If "
                "you also put another file in place, stop the server first and do it again.",
                self._path,
            )
            self._let_go()
        elif wal is not None and wal.size:
            if not closing and wal == self._wal_seen and time.monotonic() >= self._retry_at:
                self._empty_wal(self._conn)
                now, wal, steady = self._files()
        elif steady and self._seen is not None and wal == self._wal_seen and now != self._seen:
            # SQLite writes the database only while the WAL has content, so this was not
            # SQLite. Its shared memory still describes the old file: a larger one reads
            # as damaged, and after a write into a smaller one no checkpoint works.
            self._say("written over")
            self._let_go()
        self._seen, self._wal_seen = (now, wal) if steady else (None, None)

    def _files(self) -> tuple[_File | None, _File | None, bool]:
        """The database, its WAL, and whether both were seen in one state."""
        wal_path = f"{os.path.realpath(self._path)}-wal"
        wal = _look(wal_path)
        now = _look(str(self._path))
        return now, wal, _look(wal_path) == wal

    def _side_files(self) -> list[tuple[int, int] | None]:
        """Which files ``-wal`` and ``-shm`` are. They stay the same while they are held."""
        base = os.path.realpath(self._path)
        found = [_look(f"{base}{end}") for end in ("-wal", "-shm")]
        return [(file.device, file.inode) if file else None for file in found]

    def _is_whole(self) -> bool:
        return self._side_files() == self._sides

    def _say(self, what: str) -> None:
        # SQLite puts both files beside the file that a linked registry points to.
        name = os.path.basename(os.path.realpath(self._path))
        logger.error(
            "the registry %s was %s while this server runs: changes made since the file "
            "was saved can come back or damage it. Stop the server, delete %s-wal and "
            "%s-shm if they are still there, put the file in place again and start the "
            "server. `nova backup create` copies a registry in use.",
            self._path, what, name, name,
        )  # fmt: skip

    def _let_go(self) -> None:
        """Close without folding the WAL in, and do not open whatever is there now."""
        self._gone = True  # opening it would apply the old WAL to the new file
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _empty_wal(self, conn: sqlite3.Connection) -> None:
        try:
            # Not after a PASSIVE one, which would keep writers waiting for less time: two
            # checkpoints in a row with a writer between them is how SQLite before 3.51.3
            # can damage the file (sqlite.org/wal.html, "WAL-reset bug"). Writers wait for
            # this one: SQLite's own checkpoints keep the WAL near 4 MB, unless a long
            # reader stops them. It gives up at once when a reader or writer is in the way.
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
