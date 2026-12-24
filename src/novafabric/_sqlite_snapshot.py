"""Read a SQLite database without creating or changing any file beside it.

A database in rollback-journal mode opens ``mode=ro``: SQLite locks it and writes
nothing. A database in WAL mode cannot: a connection to it, ``mode=ro`` and the
backup API included, creates or writes its ``-shm`` index. So there are two ways.

With no ``-wal``, every transaction is in the main file, which is read in place with
``immutable=1``: no locks, no files, no copy. SQLite then never looks for changes, so
each read is checked afterwards: still no ``-wal``, and the same inode, size,
modification and change times and header change counter. Otherwise it is repeated, and
after that taken from a copy.

The change time is what catches a page rewritten in place with the size kept and the
modification time put back, which ``os.utime`` can do and cannot do to the change time.
The counter adds little in WAL mode, where a commit does not bump it: it moves when a
checkpoint writes a changed header page (the database grew or was vacuumed) or another
database is copied over the file.

A kernel with coarse file times gives two writes in one tick the same times, so an in-place
read does not start until the file's last change is 20 ms old; it waits at most that long.
What stays: a file system with coarser times than that (whole seconds), or a network file
system whose clock runs behind this host's.

With a ``-wal``, the database and its WAL are copied into a private temporary
directory, SQLite recovers the copy there, and the result is loaded into memory. A
copy taken while another process writes is accepted only when it is one committed
state:

* the WAL header is the same before and after. It changes when the WAL is restarted
  or removed, so every page a checkpoint wrote into the database meanwhile is also in
  the copied WAL, which takes precedence; frames appended meanwhile are either whole
  transactions or ignored.
* with no WAL to cover them, the database did not change: same size, time and bytes.

Otherwise the copy is taken again, until a deadline.

Closing *any* descriptor of a file drops every POSIX lock this process holds on it,
SQLite's own included. This process may be writing the database (it sealed a capsule and
now verifies it), so the database descriptor is kept open for as long as the file
exists. SQLite takes no lock on the WAL, which is opened and closed normally, and it
defers closing its own descriptors while the process holds a lock.
"""

from __future__ import annotations

import errno
import os
import sqlite3
import stat
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple, TypeVar

__all__ = ["NoWriteReader", "read_without_writing"]

_T = TypeVar("_T")

#: In-place reads a writer may overtake before the copy is used instead.
_IDLE_ATTEMPTS = 2
#: The youngest a last change may be when an in-place read starts.
_SETTLE_NS = 20_000_000

_DEADLINE_SECONDS = 10.0
_LONGEST_PAUSE_SECONDS = 0.02
_CHUNK = 1 << 20
_WAL_HEADER_BYTES = 32
#: Bytes 18-19 of the database header: the file format versions, 2 for WAL.
_VERSIONS_AT = 18
_WAL_VERSIONS = b"\x02\x02"
#: Bytes 24-27 of the database header: the file change counter.
_COUNTER_AT = 24
_COUNTER_BYTES = 4
_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_BINARY", 0)
)

#: ``(device, inode) -> descriptor`` of each database read; see the module docstring.
_HELD: dict[tuple[int, int], int] = {}
_LOCK = threading.Lock()


def _open_regular(path: Path) -> tuple[int, os.stat_result]:
    """A descriptor on the regular file at *path*, never through a link."""
    fd = os.open(path, _FLAGS)
    found = os.fstat(fd)
    if not stat.S_ISREG(found.st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, "not a regular file", str(path))
    return fd, found


def _held_descriptor(db: Path) -> int:
    """The kept descriptor on *db*. Call with ``_LOCK`` held."""
    for key, fd in list(_HELD.items()):
        if os.fstat(fd).st_nlink == 0:  # deleted or replaced: its locks guard nothing
            os.close(fd)
            del _HELD[key]
    current = os.lstat(db)
    held = _HELD.get((current.st_dev, current.st_ino))
    if held is not None:
        return held
    fd, found = _open_regular(db)
    return _HELD.setdefault((found.st_dev, found.st_ino), fd)


def _state(db: Path, wal: Path) -> tuple[int, int, int, bytes]:
    """The database's inode, size and time, and the WAL header (empty with no WAL)."""
    info = os.lstat(db)
    try:
        fd, _ = _open_regular(wal)
    except FileNotFoundError:
        header = b""
    else:
        try:
            header = os.read(fd, _WAL_HEADER_BYTES)
        finally:
            os.close(fd)
    return info.st_ino, info.st_size, info.st_mtime_ns, header


def _copy(fd: int, target: Path) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    with open(target, "wb") as out:
        while chunk := os.read(fd, _CHUNK):
            out.write(chunk)


def _same_bytes(fd: int, copy: Path) -> bool:
    os.lseek(fd, 0, os.SEEK_SET)
    with open(copy, "rb") as copied:
        while chunk := os.read(fd, _CHUNK):
            if copied.read(len(chunk)) != chunk:
                return False
        return not copied.read(1)


def _copy_once(db: Path, target: Path) -> bool:
    """Copy *db* and its WAL to *target*; whether the copy is one committed state.

    Call with ``_LOCK`` held: the kept descriptor has one file offset.
    """
    wal = Path(f"{db}-wal")
    target_wal = Path(f"{target}-wal")
    source = _held_descriptor(db)
    before = _state(db, wal)
    _copy(source, target)
    target_wal.unlink(missing_ok=True)
    try:
        wal_fd, _ = _open_regular(wal)
    except FileNotFoundError:
        pass
    else:
        try:
            _copy(wal_fd, target_wal)
        finally:
            os.close(wal_fd)
    inode, header = os.fstat(source).st_ino, before[3]
    if len(header) == _WAL_HEADER_BYTES:
        after = _state(db, wal)
        return inode == before[0] == after[0] and after[3] == header
    unchanged = _same_bytes(source, target)
    return unchanged and inode == before[0] and _state(db, wal) == before


def _copy_database(db: Path, target: Path) -> None:
    """Copy *db* and its WAL to *target*, retrying while a writer moves them."""
    deadline = time.monotonic() + _DEADLINE_SECONDS
    pause = 0.001
    while True:
        with _LOCK:
            if _copy_once(db, target):
                return
        if time.monotonic() >= deadline:
            raise OSError(errno.EBUSY, "the database kept changing while it was read", str(db))
        time.sleep(pause)
        pause = min(pause * 2, _LONGEST_PAUSE_SECONDS)


def _in_wal_mode(db: Path) -> bool:
    """Whether SQLite would open *db* in WAL mode (its header says so, or a WAL is there)."""
    wal = Path(f"{db}-wal")
    if wal.exists() or wal.is_symlink():
        return True
    with _LOCK:
        fd = _held_descriptor(db)
        os.lseek(fd, _VERSIONS_AT, os.SEEK_SET)
        return os.read(fd, len(_WAL_VERSIONS)) == _WAL_VERSIONS


def _open_snapshot(db: Path) -> sqlite3.Connection:
    """An in-memory, query-only copy of the database at *db*, WAL frames included.

    Raises:
        OSError: a file cannot be read, is not a regular file (a link included),
            or the database kept changing until the deadline.
        sqlite3.DatabaseError: the copy is not a SQLite database.
    """
    memory = sqlite3.connect(":memory:", check_same_thread=False)
    try:
        with tempfile.TemporaryDirectory(prefix="nova-read-") as private:
            copy = Path(private) / "copy.db"
            _copy_database(db, copy)
            disk = sqlite3.connect(f"{copy.as_uri()}?mode=rw", uri=True)
            try:
                disk.backup(memory)
            finally:
                disk.close()
        memory.execute("PRAGMA query_only=ON")
    except BaseException:
        memory.close()
        raise
    return memory


class _IdleState(NamedTuple):
    """What an in-place read is checked against."""

    inode: int
    size: int
    modified_ns: int
    changed_ns: int
    counter: bytes


def _idle_state(db: Path) -> _IdleState | None:
    """The state of a database with no WAL; ``None`` when a WAL is there."""
    wal = Path(f"{db}-wal")
    if wal.exists() or wal.is_symlink():
        return None
    with _LOCK:  # the kept descriptor: closing one of our own would drop SQLite's locks
        fd = _held_descriptor(db)
        os.lseek(fd, _COUNTER_AT, os.SEEK_SET)
        counter = os.read(fd, _COUNTER_BYTES)
        info = os.fstat(fd)
    return _IdleState(info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, counter)


def _let_the_file_clock_move_on(state: _IdleState) -> None:
    """Wait until a later write must get later times than those in *state*.

    File times advance once a kernel tick (10 ms at most). Writes no probe file, and a
    time in the future is waited for no longer than any other.
    """
    newest = max(state.modified_ns, state.changed_ns)
    wait = min(newest + _SETTLE_NS - time.time_ns(), _SETTLE_NS)
    if wait > 0:
        time.sleep(wait / 1e9)


class NoWriteReader:
    """The existing database at *db_path*, opened to be read, writing no file.

    Query it through :meth:`read`, which repeats a query that a writer overtook, so
    each call sees one committed state. A later call may see a newer one.

    Raises:
        OSError: a file cannot be read, is not a regular file (a link included),
            or the database kept changing until the deadline.
        sqlite3.DatabaseError: the file is not a SQLite database.
    """

    connection: sqlite3.Connection

    def __init__(self, db_path: Path) -> None:
        self._db = db_path.resolve()
        self._overtaken = 0
        self._open()

    def _open(self) -> None:
        #: The file as it was when opened in place; ``None`` when reads need no check.
        self._in_place: _IdleState | None = None
        #: Whether :attr:`connection` shows one state for as long as it is the connection:
        #: a copy, or a file that :meth:`read` checks. Then what a read got from it still
        #: holds in a later read, whose own check finds a change since.
        self.keeps_one_state = True
        uri = f"{self._db.as_uri()}?mode=ro"
        if not _in_wal_mode(self._db):
            self.keeps_one_state = False
            self.connection = sqlite3.connect(uri, uri=True, check_same_thread=False)
            return
        state = _idle_state(self._db) if self._overtaken < _IDLE_ATTEMPTS else None
        if state is None:
            self.connection = _open_snapshot(self._db)
            return
        self._in_place = state
        _let_the_file_clock_move_on(state)
        self.connection = sqlite3.connect(
            f"{uri}&immutable=1", uri=True, check_same_thread=False
        )

    def read(self, query: Callable[[sqlite3.Connection], _T]) -> _T:
        """``query(connection)``, run again if the database changed under it.

        *query* must be safe to repeat. What it raises from an unchanged database
        is raised.
        """
        while True:
            connection, state = self.connection, self._in_place
            if state is None:
                return query(connection)
            try:
                result = query(connection)
            except Exception:
                if self._unchanged(connection, state):
                    raise
            else:
                if self._unchanged(connection, state):
                    return result
            if connection is self.connection:  # not already reopened by a nested read
                connection.close()
                self._overtaken += 1
                self._open()

    def _unchanged(self, connection: sqlite3.Connection, state: _IdleState) -> bool:
        return connection is self.connection and _idle_state(self._db) == state

    def close(self) -> None:
        self.connection.close()


def read_without_writing(db_path: Path, query: Callable[[sqlite3.Connection], _T]) -> _T:
    """One :meth:`NoWriteReader.read` of *db_path*."""
    reader = NoWriteReader(db_path)
    try:
        return reader.read(query)
    finally:
        reader.close()
