"""Open a SQLite database for reading without creating or changing any file beside it.

A database in rollback-journal mode opens ``mode=ro``: SQLite locks it and writes
nothing. A database in WAL mode cannot: a connection to it, ``mode=ro`` and the
backup API included, creates or writes its ``-shm`` index. So the database and its
WAL are copied into a private temporary directory, SQLite recovers the copy there,
and the result is loaded into memory.

A copy taken while another process writes is accepted only when it is one committed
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

_DEADLINE_SECONDS = 10.0
_LONGEST_PAUSE_SECONDS = 0.02
_CHUNK = 1 << 20
_WAL_HEADER_BYTES = 32
#: Bytes 18-19 of the database header: the file format versions, 2 for WAL.
_VERSIONS_AT = 18
_WAL_VERSIONS = b"\x02\x02"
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


def open_without_writing(db_path: Path) -> sqlite3.Connection:
    """A connection to the existing database at *db_path* that writes no file.

    In rollback-journal mode it is an ordinary ``mode=ro`` connection. In WAL mode it
    is an in-memory copy of one committed state, the WAL's frames included.

    Raises:
        OSError: a file cannot be read, is not a regular file (a link included),
            or the database kept changing until the deadline.
        sqlite3.DatabaseError: the file is not a SQLite database.
    """
    resolved = db_path.resolve()
    if not _in_wal_mode(resolved):
        return sqlite3.connect(
            f"{resolved.as_uri()}?mode=ro", uri=True, check_same_thread=False
        )
    return _open_snapshot(resolved)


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
