"""The time limit of a redaction, and the writes it holds back until the scan has ended.

``nova redact`` and ``nova serve``'s redact route scan under :func:`time_limit` with their
writes in a :class:`StagedRedaction`: when the limit is reached, nothing has been written,
so the capsule is as it was and no part of it passes for redacted. The writes that follow a
scan are not one step: they can stop part way. The scan at the end of a capture is not
limited, because a scan stopped there would leave the run stored unredacted.

The limit is cooperative: the scanner calls :func:`checkpoint` between rules, pieces of a
text, records and findings. One such step is not interrupted, so a scan can run over the
limit by the time of one step.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from novafabric._capsule_fs import replace_capsule_file

DEFAULT_TIME_LIMIT_SECONDS = 600
MIN_TIME_LIMIT_SECONDS = 1
#: A day. There is no "off": an operator with a very large run raises the limit.
MAX_TIME_LIMIT_SECONDS = 86_400
ENV_TIME_LIMIT = "NOVAFABRIC_REDACT_TIME_LIMIT"

#: Redacted bytes held in memory before the rest goes to a private temporary folder.
_HELD_IN_MEMORY_BYTES = 64 * 1024 * 1024
_CHUNK_BYTES = 1 << 20

_clock = time.monotonic
#: ``(deadline, limit)`` of the redaction running in this context, if it has one.
_deadline: ContextVar[tuple[float, int] | None] = ContextVar("redaction_deadline", default=None)


class RedactionTimeLimitError(Exception):
    """The redaction reached its time limit before the scan had ended."""

    def __init__(self, seconds: int) -> None:
        super().__init__(f"the redaction time limit of {seconds} s was reached")
        self.seconds = seconds


class UnreadableFolderError(Exception):
    """A folder the redaction has to read cannot be read; nothing was written."""

    def __init__(self, ref: str) -> None:
        super().__init__(f"cannot read the folder {ref}")


class CapsuleChangedError(Exception):
    """The capsule changed between the scan and the writes it asked for."""


def resolve_time_limit(explicit: int | None = None) -> int:
    """The limit in seconds: *explicit*, else :data:`ENV_TIME_LIMIT`, else the default.

    Raises:
        ValueError: the value is not a whole number of seconds inside the bounds.
    """
    raw = os.environ.get(ENV_TIME_LIMIT, "").strip() if explicit is None else str(explicit)
    if not raw:
        return DEFAULT_TIME_LIMIT_SECONDS
    try:
        seconds = int(raw)
    except ValueError:
        seconds = 0
    if not MIN_TIME_LIMIT_SECONDS <= seconds <= MAX_TIME_LIMIT_SECONDS:
        source = ENV_TIME_LIMIT if explicit is None else "the time limit"
        raise ValueError(
            f"{source} must be a whole number of seconds from {MIN_TIME_LIMIT_SECONDS} "
            f"to {MAX_TIME_LIMIT_SECONDS}"
        )
    return seconds


@contextmanager
def time_limit(seconds: int) -> Iterator[None]:
    """Make :func:`checkpoint` raise once *seconds* have passed inside this block."""
    token = _deadline.set((_clock() + seconds, seconds))
    try:
        yield
    finally:
        _deadline.reset(token)


def checkpoint() -> None:
    """Stop here if this context has a time limit and it is used up.

    Raises:
        RedactionTimeLimitError: the limit is reached.
    """
    deadline = _deadline.get()
    if deadline is not None and _clock() >= deadline[0]:
        raise RedactionTimeLimitError(deadline[1])


#: Device, inode, size, modification and change time: any write changes one of them.
_Identity = tuple[int, int, int, int, int]


def _identity(path: Path) -> _Identity | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


class StagedRedaction:
    """The rewrites and removals of one scan, applied only when :meth:`commit` is called.

    Leaving the block without a commit drops them. What is held is already redacted.
    """

    def __init__(self, capsule_dir: Path) -> None:
        self._root = capsule_dir
        #: ``ref -> (new content, file mode)``; content ``None`` removes the file.
        self._writes: dict[str, tuple[bytes | Path | None, int | None]] = {}
        self._files: Callable[[], Iterable[str]] = tuple
        self._seen: dict[str, _Identity | None] = {}
        self._held = 0
        self._spool: Path | None = None

    def __enter__(self) -> StagedRedaction:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._writes.clear()
        if self._spool is not None:
            shutil.rmtree(self._spool, ignore_errors=True)
            self._spool = None

    def watch(self, files: Callable[[], Iterable[str]]) -> None:
        """Note, before the scan reads them, the files *files* lists and how they are."""
        self._files = files
        self._seen = self._look()

    def _look(self) -> dict[str, _Identity | None]:
        return {ref: _identity(self._root / ref) for ref in self._files()}

    def replace(self, ref: str, data: bytes | Iterable[bytes], *, file_mode: int) -> None:
        """Hold *data* as the new content of *ref*."""
        chunks = iter([data] if isinstance(data, bytes) else data)
        held: list[bytes] = []
        size = 0
        for chunk in chunks:
            held.append(chunk)
            size += len(chunk)
            if self._held + size > _HELD_IN_MEMORY_BYTES:
                self._writes[ref] = (self._to_disk(held, chunks), file_mode)
                return
        self._held += size
        self._writes[ref] = (b"".join(held), file_mode)

    def _to_disk(self, held: list[bytes], rest: Iterator[bytes]) -> Path:
        if self._spool is None:
            self._spool = Path(tempfile.mkdtemp(prefix="nova-redact-"))  # mode 0700
        fd, name = tempfile.mkstemp(dir=self._spool)
        with os.fdopen(fd, "wb") as out:
            for chunk in held:
                out.write(chunk)
            held.clear()
            for chunk in rest:
                out.write(chunk)
        return Path(name)

    def remove(self, ref: str) -> None:
        """Hold the removal of *ref*."""
        self._writes[ref] = (None, None)

    def check_unchanged(self) -> None:
        """Refuse when the files the scan was to read are no longer what it read.

        Every one of them, not only those with a write held, and the list itself: a
        secret added to a clean file, or in a new one, must not pass for redacted.

        Raises:
            CapsuleChangedError: a file was changed, added or removed.
        """
        if self._look() != self._seen:
            # No file name: it can itself hold the secret.
            raise CapsuleChangedError("a file of the capsule changed while it was scanned")

    @property
    def refs(self) -> tuple[str, ...]:
        """The files :meth:`commit` will write or remove."""
        return tuple(self._writes)

    def commit(self, *, operation: str) -> None:
        """Apply what is held, one file after another, each replaced in one step.

        Not one step as a whole: when this raises (a full disk, a folder that cannot be
        written, an interrupt), some writes may have been made and others not.
        """
        for ref, (content, file_mode) in self._writes.items():
            if content is None:
                (self._root / ref).unlink()
                continue
            replace_capsule_file(
                self._root,
                ref,
                content if isinstance(content, bytes) else _chunks(content),
                operation=operation,
                file_mode=file_mode,
            )
        self._writes.clear()


def _chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as fh:
        yield from iter(lambda: fh.read(_CHUNK_BYTES), b"")
