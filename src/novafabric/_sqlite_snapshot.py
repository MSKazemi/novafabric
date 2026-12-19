"""Open a SQLite database for reading without creating or changing any file beside it.

Any SQLite connection to such a file, ``mode=ro`` included, creates or writes its
``-shm`` index. So the database and its WAL are copied into a private temporary
directory, SQLite recovers the copy there, and the result is loaded into memory.

Closing *any* descriptor of a file drops every POSIX lock this process holds on it,
SQLite's own included. This process may be writing the database (it sealed a capsule and
now verifies it), so the database descriptor is kept open for as long as the file
exists. SQLite takes no lock on the WAL, which is opened and closed normally.
"""

from __future__ import annotations

import errno
import os
import sqlite3
import stat
import tempfile
import threading
import time
from pathlib import Path

__all__ = ["open_without_writing"]

_ATTEMPTS = 5
_CHUNK = 1 << 20
_WAL_HEADER_BYTES = 32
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


def _state(db: Path, wal: Path) -> tuple[int, int, int, bytes | None]:
    """What changes if a checkpoint wrote the database or restarted the WAL.

    Frames appended to the WAL change none of it: SQLite ignores a half-copied
    transaction, so a busy writer does not make the read fail.
    """
    info = os.lstat(db)
    try:
        fd, _ = _open_regular(wal)
    except FileNotFoundError:
        header = None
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


def _copy_log(db: Path, target: Path) -> None:
    """Copy *db* and its WAL to *target*, as they were at one checkpoint."""
    wal = Path(f"{db}-wal")
    target_wal = Path(f"{target}-wal")
    for attempt in range(_ATTEMPTS):
        with _LOCK:  # the kept descriptor has one file offset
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
            if _state(db, wal) == before and os.fstat(source).st_ino == before[0]:
                return
        time.sleep(0.02 * (attempt + 1))
    raise OSError(errno.EBUSY, "the log kept being checkpointed while it was read", str(db))


def open_without_writing(db_path: Path) -> sqlite3.Connection:
    """A connection to the existing database at *db_path* that writes no file.

    With no ``-wal`` or ``-shm`` beside it every transaction is in the main file,
    which is opened ``immutable=1``: no locks, nothing created. With either one, the
    connection is an in-memory copy that includes the WAL's frames.

    Raises:
        OSError: a file cannot be read, is not a regular file (a link included),
            or the database would not hold still.
        sqlite3.DatabaseError: the file is not a SQLite database.
    """
    resolved = db_path.resolve()
    side_files = (Path(f"{resolved}-wal"), Path(f"{resolved}-shm"))
    if not any(p.exists() or p.is_symlink() for p in side_files):
        return sqlite3.connect(
            f"{resolved.as_uri()}?mode=ro&immutable=1", uri=True, check_same_thread=False
        )
    return _open_snapshot(resolved)


def _open_snapshot(db: Path) -> sqlite3.Connection:
    """An in-memory, query-only copy of the database at *db*, WAL frames included.

    Raises:
        OSError: a file cannot be read, is not a regular file (a link included),
            or the log would not hold still.
        sqlite3.DatabaseError: the copy is not a SQLite database.
    """
    memory = sqlite3.connect(":memory:", check_same_thread=False)
    try:
        with tempfile.TemporaryDirectory(prefix="nova-merkle-") as private:
            copy = Path(private) / "log.db"
            _copy_log(db, copy)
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
