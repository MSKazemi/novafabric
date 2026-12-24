"""Room for an audit entry, claimed before the work it records.

A delete writes its entry last, when the capsule is gone. When the audit log cannot take
it then, the evidence of the delete is lost. So the room is claimed first, and a delete
that cannot have it is refused while the capsule is still whole.
"""

from __future__ import annotations

import errno
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from ._log import _write_all, refuse_sealed_log

#: Enough for the entries of one group of a sweep (20); one entry is about 1 KB.
ROOM_BYTES = 32 * 1024

#: The directory takes no new file; the log in it may still take an entry.
_NO_NEW_FILE = (errno.EACCES, errno.EPERM, errno.EROFS)


@contextmanager
def audit_room(log_path: Path) -> Iterator[None]:
    """Hold :data:`ROOM_BYTES` on the volume of *log_path* until the block ends.

    Append the entry right after the block. The space is held in a temporary file
    without a name, so a killed process leaves nothing. Another process can still take
    the space between the two, so the append can fail: this makes it rare, not impossible.

    A log that exists is also opened as an append opens it: space beside a read-only log,
    or a path that is no file, takes no entry. Where only the log itself may be written,
    not its directory, that check is all, and no space is held.

    Raises:
        OSError: the volume is full or cannot be written, the log does not open for
            appending or is not a regular file, or it is inside a sealed capsule.
            Nothing was changed.
    """
    refuse_sealed_log(log_path)
    try:
        held = _claim(Path(os.path.realpath(log_path)))  # a link may lead to another volume
    except OSError as exc:  # name the log, not a temporary file
        raise OSError(exc.errno, exc.strerror, str(log_path)) from exc
    try:
        yield
    finally:
        if held is not None:
            os.close(held)


def _claim(path: Path) -> int | None:
    """A descriptor that holds the space beside *path*, or ``None``: no new file allowed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with suppress(FileNotFoundError):  # the first entry makes it
        _check_appendable(path)
    try:
        with tempfile.TemporaryFile(dir=path.parent, buffering=0) as unnamed:
            held = os.dup(unnamed.fileno())
    except OSError as exc:
        if exc.errno not in _NO_NEW_FILE:
            raise
        _check_appendable(path)  # and here it must exist
        return None
    try:
        _write_all(held, os.urandom(ROOM_BYTES))  # zeros could be compressed away
        os.fsync(held)  # some file systems report a full volume only here
    except OSError:
        os.close(held)
        raise
    return held


def _check_appendable(path: Path) -> None:
    """Open *path* with the access :meth:`AuditLog.append` needs. Changes nothing."""
    fd = os.open(path, os.O_RDWR | os.O_APPEND)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):  # a device or pipe keeps no entry
            raise OSError(errno.EINVAL, "not a regular file")
    finally:
        os.close(fd)
