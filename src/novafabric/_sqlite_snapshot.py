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

import contextlib
import errno
import os
import sqlite3
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NamedTuple, TypeVar

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

__all__ = ["CopyLimit", "NoWriteReader", "SnapshotTooLargeError", "read_without_writing"]

_T = TypeVar("_T")


class SnapshotTooLargeError(OSError):
    """The database can only be read from a copy now, and is over the caller's limit."""


class CopyLimit(NamedTuple):
    """How large a copy may be, and the ``time.monotonic()`` by which it must be made.

    A read in place waits no longer than *deadline* for the copy of another thread.
    """

    most_bytes: int | None = None
    deadline: float | None = None

    def check(self, copied: int = 0) -> None:
        """Raises:
            SnapshotTooLargeError: *copied* bytes are too many.
            TimeoutError: it is too late.
        """
        if self.most_bytes is not None and copied > self.most_bytes:
            raise SnapshotTooLargeError(
                errno.EFBIG,
                f"the database is over {self.most_bytes} bytes, too large to copy to read it",
            )
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise _too_late()


def _too_late() -> TimeoutError:
    return TimeoutError(errno.ETIMEDOUT, "the database was not copied or read in time")


_NO_LIMIT = CopyLimit()

#: In-place reads a writer may overtake before the copy is used instead.
_IDLE_ATTEMPTS = 2
#: The youngest a last change may be when an in-place read starts.
_SETTLE_NS = 20_000_000

_DEADLINE_SECONDS = 10.0
_LONGEST_PAUSE_SECONDS = 0.02
_CHUNK = 1 << 20
#: Database pages loaded between two looks at the deadline.
_PAGES = 1024
#: The private folder of a copy, and all it can hold.
_PREFIX = "nova-read-"
_COPY = "copy.db"
_COPY_NAMES = frozenset({_COPY, f"{_COPY}-wal", f"{_COPY}-shm", f"{_COPY}-journal"})
#: A folder this old that no process holds was left by one that was killed.
_LEFT_SECONDS = 3600
_WAL_HEADER_BYTES = 32
#: Bytes 18-19 of the database header: the file format versions, 2 for WAL.
_VERSIONS_AT = 18
_WAL_VERSIONS = b"\x02\x02"
#: Bytes 24-27 of the database header: the file change counter.
_COUNTER_AT = 24
_COUNTER_BYTES = 4
_BINARY = getattr(os, "O_BINARY", 0)
_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | _BINARY
)

#: ``(device, inode) -> descriptor`` of each database read; see the module docstring.
_HELD: dict[tuple[int, int], int] = {}
_LOCK = threading.Lock()


@contextlib.contextmanager
def _locked(limit: CopyLimit) -> Iterator[None]:
    """Hold ``_LOCK``, which another thread's copy may keep past the deadline of *limit*."""
    wait = -1 if limit.deadline is None else max(0, limit.deadline - time.monotonic())
    if not _LOCK.acquire(timeout=wait):
        raise _too_late()
    try:
        yield
    finally:
        _LOCK.release()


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


def _copy(fd: int, target: Path, limit: CopyLimit, copied: int = 0) -> int:
    """Copy the file *fd* to *target*, for its owner only; *copied* and its bytes."""
    os.lseek(fd, 0, os.SEEK_SET)
    private = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _BINARY, 0o600)
    with open(private, "wb") as out:
        while chunk := os.read(fd, _CHUNK):
            copied += len(chunk)
            limit.check(copied)
            out.write(chunk)
    return copied


def _copy_size(db: Path) -> int:
    """The bytes a copy of *db* and its WAL takes now."""
    try:
        wal = os.lstat(f"{db}-wal").st_size
    except FileNotFoundError:
        wal = 0
    return os.lstat(db).st_size + wal


def _same_bytes(fd: int, copy: Path, limit: CopyLimit) -> bool:
    os.lseek(fd, 0, os.SEEK_SET)
    with open(copy, "rb") as copied:
        while chunk := os.read(fd, _CHUNK):
            limit.check()
            if copied.read(len(chunk)) != chunk:
                return False
        return not copied.read(1)


def _copy_once(db: Path, target: Path, limit: CopyLimit) -> bool:
    """Copy *db* and its WAL to *target*; whether the copy is one committed state.

    Call with ``_LOCK`` held: the kept descriptor has one file offset.
    """
    wal = Path(f"{db}-wal")
    target_wal = Path(f"{target}-wal")
    source = _held_descriptor(db)
    before = _state(db, wal)
    copied = _copy(source, target, limit)
    target_wal.unlink(missing_ok=True)
    try:
        wal_fd, _ = _open_regular(wal)
    except FileNotFoundError:
        pass
    else:
        try:
            _copy(wal_fd, target_wal, limit, copied)
        finally:
            os.close(wal_fd)
    inode, header = os.fstat(source).st_ino, before[3]
    if len(header) == _WAL_HEADER_BYTES:
        after = _state(db, wal)
        return inode == before[0] == after[0] and after[3] == header
    unchanged = _same_bytes(source, target, limit)
    return unchanged and inode == before[0] and _state(db, wal) == before


def _copy_database(db: Path, target: Path, limit: CopyLimit) -> None:
    """Copy *db* and its WAL to *target*, retrying while a writer moves them."""
    limit.check(_copy_size(db))
    deadline = time.monotonic() + _DEADLINE_SECONDS
    pause = 0.001
    while True:
        with _locked(limit):
            if _copy_once(db, target, limit):
                return
        limit.check()
        if time.monotonic() >= deadline:
            raise OSError(errno.EBUSY, "the database kept changing while it was read", str(db))
        time.sleep(pause)
        pause = min(pause * 2, _LONGEST_PAUSE_SECONDS)


def _in_wal_mode(db: Path, limit: CopyLimit) -> bool:
    """Whether SQLite would open *db* in WAL mode (its header says so, or a WAL is there)."""
    wal = Path(f"{db}-wal")
    if wal.exists() or wal.is_symlink():
        return True
    with _locked(limit):
        fd = _held_descriptor(db)
        os.lseek(fd, _VERSIONS_AT, os.SEEK_SET)
        return os.read(fd, len(_WAL_VERSIONS)) == _WAL_VERSIONS


def _remove_left_copies() -> None:
    """Remove the copies of this user that a killed process left, and nothing else."""
    if fcntl is None:
        return
    with contextlib.suppress(OSError), os.scandir(tempfile.gettempdir()) as entries:
        for entry in entries:
            if entry.name.startswith(_PREFIX):
                with contextlib.suppress(OSError):
                    _remove_left_copy(entry.path)


def _remove_left_copy(folder: str) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        found = os.fstat(fd)
        if found.st_uid != os.getuid() or time.time() - found.st_mtime < _LEFT_SECONDS:
            return
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # fails while a process holds it
        names = os.listdir(fd)
        if _COPY_NAMES.issuperset(names):
            for name in names:
                os.unlink(name, dir_fd=fd)
            os.rmdir(folder)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _private_folder() -> Iterator[Path]:
    """A new folder for one copy, held so that :func:`_remove_left_copies` leaves it."""
    _remove_left_copies()
    with tempfile.TemporaryDirectory(prefix=_PREFIX) as folder:
        if fcntl is None:
            yield Path(folder)
            return
        fd = os.open(folder, os.O_RDONLY | os.O_CLOEXEC)
        try:
            with contextlib.suppress(OSError):  # no locks here: then none is removed either
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield Path(folder)
        finally:
            os.close(fd)


def _open_snapshot(db: Path, limit: CopyLimit) -> sqlite3.Connection:
    """An in-memory, query-only copy of the database at *db*, WAL frames included.

    Raises:
        SnapshotTooLargeError, TimeoutError: the copy is over *limit*.
        OSError: a file cannot be read, is not a regular file (a link included),
            or the database kept changing until the deadline.
        sqlite3.DatabaseError: the copy is not a SQLite database.
    """
    memory = sqlite3.connect(":memory:", check_same_thread=False)
    try:
        with _private_folder() as private:
            copy = private / _COPY
            _copy_database(db, copy, limit)
            disk = sqlite3.connect(f"{copy.as_uri()}?mode=rw", uri=True)
            try:
                disk.backup(memory, pages=_PAGES, progress=lambda *_: limit.check())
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


def _idle_state(db: Path, limit: CopyLimit = _NO_LIMIT) -> _IdleState | None:
    """The state of a database with no WAL; ``None`` when a WAL is there."""
    wal = Path(f"{db}-wal")
    if wal.exists() or wal.is_symlink():
        return None
    # The kept descriptor: closing one of our own would drop SQLite's locks.
    with _locked(limit):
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

    *limit* is for a copy, which is held on disk and then in memory. Its deadline is also
    for the wait for another thread's copy.

    Raises:
        SnapshotTooLargeError: a copy is needed and is over *limit*.
        TimeoutError: a copy, or the wait for another one, is over *limit*. :meth:`read`
            raises it too.
        OSError: a file cannot be read, is not a regular file (a link included),
            or the database kept changing until the deadline.
        sqlite3.DatabaseError: the file is not a SQLite database.
    """

    connection: sqlite3.Connection

    def __init__(self, db_path: Path, *, limit: CopyLimit = _NO_LIMIT) -> None:
        self._db = db_path.resolve()
        self._limit = limit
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
        if not _in_wal_mode(self._db, self._limit):
            self.keeps_one_state = False
            self.connection = sqlite3.connect(uri, uri=True, check_same_thread=False)
            return
        state = None
        if self._overtaken < _IDLE_ATTEMPTS:
            state = _idle_state(self._db, self._limit)
        if state is None:
            self.connection = _open_snapshot(self._db, self._limit)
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
        return connection is self.connection and _idle_state(self._db, self._limit) == state

    def close(self) -> None:
        self.connection.close()


def read_without_writing(
    db_path: Path,
    query: Callable[[sqlite3.Connection], _T],
    *,
    limit: CopyLimit = _NO_LIMIT,
) -> _T:
    """One :meth:`NoWriteReader.read` of *db_path*."""
    reader = NoWriteReader(db_path, limit=limit)
    try:
        return reader.read(query)
    finally:
        reader.close()
