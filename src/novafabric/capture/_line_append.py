"""Append one JSONL record so that a failed write leaves no partial line behind.

When the disk fills part way through an append (``ENOSPC``, ``EDQUOT``, or a
file-size limit), ``write(2)`` can store a prefix of the record before the next
call fails. Through a buffered file object that prefix stays in the stream: a
line with no newline at its end, and the next record that does get written is
glued onto it, so both are lost to every reader.

:func:`append_line` writes the record with ``os.write`` on the descriptor and,
when a write fails after storing part of it, cuts that part off again with
``ftruncate``. The cut is made only when the file still ends exactly where the
partial record ends -- no other process appended after it -- so another writer's
record is never removed (a process that appends between that check and the cut
is the one case not covered). The original error is re-raised either way: the
caller counts the record as dropped, as it did before.
"""

from __future__ import annotations

import errno
import os
from typing import BinaryIO


def append_line(f: BinaryIO, line: bytes) -> None:
    """Write *line* (one whole record, ending in a newline) to *f*.

    *f* is a file object opened for append (``O_APPEND``). Raises the
    ``OSError`` of the failed write; before raising, removes the bytes this call
    stored when that is safe (see the module docstring).
    """
    fd = f.fileno()
    f.flush()  # nothing should be buffered, but never write behind buffered bytes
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
                contiguous = False  # another writer's bytes landed in between
            written += n
    except OSError:
        if written and contiguous:
            _remove_partial(fd, start, start + written)
        raise


def _remove_partial(fd: int, start: int, end: int) -> None:
    """Truncate the file back to *start* if it still ends at *end*. Never raises."""
    try:
        if os.fstat(fd).st_size == end:
            os.ftruncate(fd, start)
    except OSError:
        pass  # the partial line stays; readers report it as a torn final line
