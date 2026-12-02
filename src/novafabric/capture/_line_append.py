"""Append one JSONL record so that a failed write leaves no partial line behind.

When the disk fills part way through an append (``ENOSPC``, ``EDQUOT``, or a
file-size limit), ``write(2)`` can store a prefix of the record before the next
call fails. Through a buffered file object that prefix stayed in the stream: a
line with no newline at its end, and the next record that did get written was
glued onto it, so both were lost to every reader.

:func:`append_line` writes the record with ``os.write`` on the descriptor while
holding an advisory exclusive lock on the file (``flock(LOCK_EX)``). Every
capture writer appends through it -- ``CapsuleWriter`` (also used by the API and
MCP proxies and by the workload's own hooks) and ``EventRecorder`` -- so two
processes' records never interleave, and when a write fails after storing part
of a record, that part is cut off again with ``ftruncate`` before the error is
re-raised (the caller counts the record as dropped, as before). The cut is also
made on an interruption (``KeyboardInterrupt``) between two partial writes.

The lock is bounded: :func:`append_line` waits at most :data:`LOCK_WAIT_S` for
it (a process that holds the lock and never lets go cannot stall capture), and
where ``flock`` is unavailable (Windows, or a filesystem that refuses it) the
append runs unlocked. Unlocked, the cut is made only when the file still ends
exactly where the partial record ends; when another writer appended after it the
partial bytes stay, and readers report the unparseable line
(:mod:`novafabric._capsule_incomplete`, ``nova validate``).
"""

from __future__ import annotations

import errno
import os
import time
from typing import BinaryIO

try:  # POSIX only
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows: appends run unlocked
    _fcntl = None  # type: ignore[assignment]

#: Longest wait for the append lock before appending without it.
LOCK_WAIT_S = 2.0
_LOCK_POLL_S = 0.001


def _lock(fd: int) -> bool:
    """Take an exclusive ``flock`` on *fd* within :data:`LOCK_WAIT_S`; True if held."""
    if _fcntl is None:  # pragma: no cover - Windows
        return False
    deadline = time.monotonic() + LOCK_WAIT_S
    delay = _LOCK_POLL_S
    while True:
        try:
            _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(delay)
            delay = min(delay * 2, 0.05)
        except OSError:
            return False  # the filesystem does not support flock: append unlocked


def _unlock(fd: int) -> None:
    try:
        _fcntl.flock(fd, _fcntl.LOCK_UN)
    except OSError:  # pragma: no cover - closing the descriptor releases it anyway
        pass


def append_line(f: BinaryIO, line: bytes) -> None:
    """Write *line* (one whole record, ending in a newline) to *f*.

    *f* is a file object opened for append (``O_APPEND``). Raises what the
    failed write raised; before raising, removes the bytes this call stored
    (see the module docstring for when that is not possible).
    """
    fd = f.fileno()
    f.flush()  # nothing should be buffered, but never write behind buffered bytes
    locked = _lock(fd)
    try:
        _write_whole(fd, line, locked=locked)
    finally:
        if locked:
            _unlock(fd)


def _write_whole(fd: int, line: bytes, *, locked: bool) -> None:
    view = memoryview(line)
    written = 0
    start = -1
    contiguous = True
    try:
        while written < len(view):
            n = os.write(fd, view[written:])
            if n <= 0:  # pragma: no cover - POSIX write() raises instead
                raise OSError(errno.EIO, "write stored no bytes")
            # O_APPEND: the offset now sits just past the bytes this write stored.
            end = os.lseek(fd, 0, os.SEEK_CUR)
            if start < 0:
                start = end - n
            elif end - n != start + written:
                contiguous = False  # an unlocked writer's bytes landed in between
            written += n
    except BaseException:
        if written and contiguous:
            _remove_partial(fd, start, start + written)
        raise


def _remove_partial(fd: int, start: int, end: int) -> None:
    """Truncate the file back to *start* if it still ends at *end*. Never raises.

    Under the lock no cooperating writer can append between the check and the
    cut; unlocked, the check is what keeps another writer's record.
    """
    try:
        if os.fstat(fd).st_size == end:
            os.ftruncate(fd, start)
    except OSError:
        pass  # the partial line stays; readers report it
