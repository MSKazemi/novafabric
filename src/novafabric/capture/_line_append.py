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

A writer killed mid-record (``SIGKILL`` between two partial writes) leaves
bytes with no newline after them that no cut can remove. Before writing,
:func:`append_line` reads the stream's last byte (one ``fstat`` and one
``pread``, under the lock); when the stream is not empty and does not end in a
newline, what happens depends on the stream's readers:

* A **tolerant** stream (the default) -- one whose readers skip a line that is
  not JSON: the capture streams ``CapsuleWriter`` and ``EventRecorder`` write,
  ``assets.jsonl``, ``energy-samples.jsonl``, ``a2a-tasks.jsonl``. A newline is
  written first, in the same write as the record, so the interrupted bytes stay
  a line of their own and the new record stays whole. ``nova validate`` then
  warns about that line (``<stream>: 1 line(s) are not valid JSON objects
  (first at line N)``) instead of failing on a partial final record.
* A **strict** stream (``strict=True``) -- one whose reader rejects a whole
  line that is not JSON (:data:`~novafabric._capsule_incomplete.STRICT_STREAM_FILES`:
  ``scores.jsonl``, ``comments.jsonl``, ``attestations.jsonl`` and the
  ``lineage.jsonl`` edge ``nova migrate`` adds). The final line is judged with
  :func:`novafabric._capsule_incomplete.partial_final_line` (read back at most
  16 MiB). When it is a partial record, the append is refused with
  :class:`StreamEndsInPartialRecordError` and nothing is written, so the log
  stays readable (its readers skip a partial *final* record). A final line that
  is whole JSON without a newline (a hand-edited log) gets the newline instead.
  When the final line cannot be judged -- longer than the bound, or it cannot be
  read through the append descriptor nor through a read-only open of the same
  file -- the append is refused with :class:`StreamTailUnreadableError`. So a
  strict stream its owner may write but not read (``0o200``) is always refused:
  the read-only open helps only a caller that hands in a write-only descriptor
  for a file it may read.

When the record's write fails, the cut removes the newline written first too,
so the stream is left exactly as it was. The check reads through the append
descriptor (``open_capsule_file_for_write`` opens an append read-write, or
write-only for a stream its owner may not read); a tolerant stream that cannot
be read that way is appended to as is. Without ``pread`` the read is an
``lseek`` and a ``read``.

The lock is bounded: :func:`append_line` waits at most :data:`LOCK_WAIT_S` for
it (a process that holds the lock and never lets go cannot stall capture); a
tolerant append then runs unlocked, and a strict one is refused with
:class:`StreamLockBusyError`. Where ``flock`` is unavailable (Windows, or a
filesystem that refuses it) every append runs unlocked. Unlocked, the cut is
made only when the file still ends exactly where the partial record ends; when
another writer appended after it the partial bytes stay, and readers report the
unparseable line (:mod:`novafabric._capsule_incomplete`, ``nova validate``).
"""

from __future__ import annotations

import errno
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import BinaryIO

from novafabric._capsule_fs import CapsuleEntryError
from novafabric._capsule_incomplete import partial_final_line, read_at_fd

try:  # POSIX only
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows: appends run unlocked
    _fcntl = None  # type: ignore[assignment]

#: Longest wait for the append lock before appending without it (a strict
#: append refuses instead).
LOCK_WAIT_S = 2.0
_LOCK_POLL_S = 0.001

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)

#: :func:`_lock` outcomes.
_HELD, _BUSY, _UNSUPPORTED = "held", "busy", "unsupported"


class StrictAppendRefusedError(CapsuleEntryError):
    """A strict append was refused and nothing was written.

    A :class:`~novafabric._capsule_fs.CapsuleEntryError`, so a ``nova`` command
    that does not catch it prints one ``error:`` line and exits 2.
    """

    def __init__(self, name: str, message: str) -> None:
        self.stream = name
        super().__init__(message)


class StreamEndsInPartialRecordError(StrictAppendRefusedError):
    """A strict stream ends in a partial record; no record is appended after it."""

    def __init__(self, name: str) -> None:
        super().__init__(
            name,
            f"{name}: the last line is a partial record (an earlier append was cut "
            "short; nova validate shows it); nothing was written",
        )


class StreamTailUnreadableError(StrictAppendRefusedError):
    """A strict stream's last line could not be read back, so it was not judged."""

    def __init__(self, name: str) -> None:
        super().__init__(
            name,
            f"{name}: its last line could not be read back to check it is a whole "
            "record; nothing was written",
        )


class StreamLockBusyError(StrictAppendRefusedError):
    """Another writer held a strict stream's lock for longer than :data:`LOCK_WAIT_S`.

    Temporary: the same append can succeed once the other writer is done.
    """

    def __init__(self, name: str) -> None:
        super().__init__(
            name,
            f"{name} is busy: another writer held its lock for over {LOCK_WAIT_S:g} s; "
            "nothing was written, try again",
        )


def _lock(fd: int) -> str:
    """Take an exclusive ``flock`` on *fd* within :data:`LOCK_WAIT_S`.

    ``"held"``; ``"busy"`` when another holder kept it past the wait; or
    ``"unsupported"`` when there is no ``flock`` (Windows) or the filesystem
    refuses it.
    """
    if _fcntl is None:  # pragma: no cover - Windows
        return _UNSUPPORTED
    deadline = time.monotonic() + LOCK_WAIT_S
    delay = _LOCK_POLL_S
    while True:
        try:
            _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            return _HELD
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return _BUSY
            time.sleep(delay)
            delay = min(delay * 2, 0.05)
        except OSError:
            return _UNSUPPORTED  # the filesystem does not support flock: append unlocked


def _unlock(fd: int) -> None:
    try:
        _fcntl.flock(fd, _fcntl.LOCK_UN)
    except OSError:  # pragma: no cover - closing the descriptor releases it anyway
        pass


@contextmanager
def append_lock(f: BinaryIO, *, name: str) -> Iterator[None]:
    """Hold a strict stream's lock across a read and the :func:`append_line` built on it.

    For a record that depends on what the stream already holds. ``append_line`` on the
    same *f* takes the lock again, which ``flock`` allows, and releases it after its
    write. Raises :class:`StreamLockBusyError` past :data:`LOCK_WAIT_S`; runs unlocked
    where ``append_line`` does.
    """
    state = _lock(f.fileno())
    if state == _BUSY:
        raise StreamLockBusyError(name)
    try:
        yield
    finally:
        if state == _HELD:
            _unlock(f.fileno())


def append_line(
    f: BinaryIO,
    line: bytes,
    *,
    strict: bool = False,
    name: str = "",
    path: str | os.PathLike[str] | None = None,
) -> None:
    """Write *line* (one whole record, ending in a newline) to *f*.

    *f* is a file object opened for append (``O_APPEND``), and for reading too
    (``"a+b"`` / ``O_RDWR``) so an interrupted final record is noticed.

    *strict* marks a stream whose reader rejects a whole line that is not JSON.
    A strict append is refused -- a :class:`StrictAppendRefusedError` naming
    *name* is raised and nothing is written -- when the stream ends in a partial
    record (:class:`StreamEndsInPartialRecordError`), when its last line cannot
    be read back through *f* nor through a read-only open of *path* (the same
    file, never through a link) (:class:`StreamTailUnreadableError`), or when
    another writer holds the lock past :data:`LOCK_WAIT_S`
    (:class:`StreamLockBusyError`).

    Otherwise raises what the failed write raised; before raising, removes the
    bytes this call stored (see the module docstring for when that is not
    possible).
    """
    fd = f.fileno()
    f.flush()  # nothing should be buffered, but never write behind buffered bytes
    label = name or "the stream"
    state = _lock(fd)
    locked = state == _HELD
    try:
        if strict and state == _BUSY:
            raise StreamLockBusyError(label)
        if _needs_newline(fd, strict=strict, label=label, path=path):
            line = b"\n" + line  # one write: a failure cuts the newline off too
        _write_whole(fd, line, locked=locked)
    finally:
        if locked:
            _unlock(fd)


def append_to_log(path: str | os.PathLike[str], data: bytes) -> None:
    """Append whole lines to a log an operator named, never glued onto a torn line.

    A pipe or device (``/dev/stderr``) cannot be read back and is written as is,
    as is a file that may be written but not read.
    """
    if os.path.exists(path) and not os.path.isfile(path):
        with open(path, "ab") as stream:
            stream.write(data)
        return
    f: BinaryIO
    try:
        f = open(path, "a+b")
    except PermissionError:
        f = open(path, "ab")  # write-only: append_line then cannot check the tail
    with f:
        append_line(f, data, name=os.path.basename(path))


def _needs_newline(
    fd: int, *, strict: bool, label: str, path: str | os.PathLike[str] | None
) -> bool:
    """True when the record must start on a new line; raises for a refused strict append.

    Tolerant: one ``fstat`` and one read of the last byte through *fd*; a stream
    that cannot be read that way is appended to as is. Strict: the final line is
    judged with :func:`~novafabric._capsule_incomplete.partial_final_line`
    (through *fd*, else a read-only open of *path*); anything but a whole final
    line refuses.
    """
    try:
        size = os.fstat(fd).st_size
    except OSError:
        if strict:
            raise StreamTailUnreadableError(label) from None
        return False
    if size <= 0:
        return False
    try:
        last = read_at_fd(fd)(size - 1, 1)
        reader_fd = fd
    except OSError:
        if not strict:
            return False  # write-only descriptor: append as is
        opened = _open_reader(fd, path)
        if opened is None:
            raise StreamTailUnreadableError(label) from None
        reader_fd = opened
        try:
            last = read_at_fd(reader_fd)(size - 1, 1)
        except OSError:
            os.close(reader_fd)
            raise StreamTailUnreadableError(label) from None
    try:
        if last == b"\n":
            return False
        if not strict:
            return True
        try:
            partial = partial_final_line(read_at_fd(reader_fd), size)
        except OSError:
            raise StreamTailUnreadableError(label) from None
        if partial is False:
            return True  # whole JSON without a newline (hand-edited): add one
        if partial is None:
            raise StreamTailUnreadableError(label)  # final line beyond the read-back bound
        raise StreamEndsInPartialRecordError(label)
    finally:
        if reader_fd != fd:
            os.close(reader_fd)


def _open_reader(fd: int, path: str | os.PathLike[str] | None) -> int | None:
    """A read-only descriptor on the file *fd* writes, opened at *path*; None if not.

    The last component is never followed (``O_NOFOLLOW`` where the platform has
    it), and the descriptor must name the same file as *fd*.
    """
    if path is None:
        return None
    try:
        # O_NONBLOCK: a FIFO swapped in at *path* never blocks the open.
        rfd = os.open(path, os.O_RDONLY | _NOFOLLOW | _CLOEXEC | _NONBLOCK)
    except OSError:
        return None
    try:
        if os.path.samestat(os.fstat(rfd), os.fstat(fd)):
            return rfd
    except OSError:
        pass
    os.close(rfd)
    return None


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
