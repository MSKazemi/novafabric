"""Read one run for ``GET /api/runs/{run_id}`` within limits, or a page of it (ADR-0339).

The record files are read a line at a time. An unpaged read keeps every record,
so the whole run counts against the limits. A paged read keeps the page, and of
each other model call a fixed-size projection: the limits count what is kept, and
each other line is held to them on its own while it is counted. Either way a run
whose files are already too large is refused before any of them is read: over the
byte limit unpaged, over ``PAGED_READ_FACTOR`` times it paged.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from codecs import getincrementaldecoder
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

from novafabric._capsule_fs import CapsuleEntryError, open_capsule_file
from novafabric.capture.record_roles import (
    classify_model_calls,
    role_projection,
    split_model_calls,
)
from novafabric.diff._engine import ComparisonTooLargeError, ReadLimits, _ReadBudget
from novafabric.serve.diff_limits import PAGED_READ_FACTOR

_log = logging.getLogger(__name__)
_OPERATION = "the dashboard"
_CHUNK = 1 << 20
#: A line is decoded in pieces of this size (see ``_decode``).
_DECODE_PIECE = 1 << 16
_MODEL_CALLS = "model-calls.jsonl"
_TOOL_CALLS = "tool-calls.jsonl"
#: Each record file and the list of the run detail it fills.
_LIST_OF = {
    "trace.jsonl": "trace",
    _TOOL_CALLS: "tool_calls",
    "lineage.jsonl": "lineage",
    "assets.jsonl": "assets",
}
_RECORD_FILES = (_MODEL_CALLS, *_LIST_OF)
#: The lists of a run detail that ``limit``/``offset`` slice.
_PAGED_LISTS = (
    "trace", "model_calls", "transport_model_calls", "tool_calls", "lineage", "assets",
)


@contextmanager
def _record_file(capsule_dir: Path, name: str) -> Iterator[BinaryIO | None]:
    """The open file; ``None`` when it is absent or is not a regular file."""
    try:
        handle = open_capsule_file(capsule_dir, name, operation=_OPERATION)
    except FileNotFoundError:
        yield None
        return
    except CapsuleEntryError as exc:
        _log.warning(
            "capsule_file_not_followed",
            extra={"capsule": str(capsule_dir), "file": name, "reason": str(exc)},
        )
        yield None
        return
    with handle:
        yield handle


def _decode(line: bytes) -> str:
    """*line* as text, with at most the text and its pieces held at once.

    ``bytes.decode`` sizes its buffer for the worst case, four characters a byte, then
    shrinks it: a 4 MB line of emoji peaked at 16 MB above the 4 MB of text. Decoding in
    pieces and joining them holds the pieces and the text, twice the text.

    Raises:
        UnicodeDecodeError: *line* is not UTF-8, as ``bytes.decode`` does.
    """
    if len(line) <= _DECODE_PIECE:
        return line.decode("utf-8")
    decoder = getincrementaldecoder("utf-8")()
    view = memoryview(line)
    pieces = [
        decoder.decode(view[at : at + _DECODE_PIECE])
        for at in range(0, len(line), _DECODE_PIECE)
    ]
    pieces.append(decoder.decode(b"", final=True))
    return "".join(pieces)


def _parse(line: bytes) -> dict[str, Any] | None:
    """The record on *line*; ``None`` when it is not a JSON object."""
    try:
        record = json.loads(_decode(line))
    except (ValueError, RecursionError):
        return None
    return record if isinstance(record, dict) else None


class RunChangedError(Exception):
    """A record file was rewritten or replaced between the two reads of it."""


def _end_digest(handle: BinaryIO, size: int) -> bytes:
    """Of the last bytes before *size*, the last record among them, read unbuffered."""
    length = min(size, _CHUNK)
    return hashlib.sha256(os.pread(handle.fileno(), length, size - length)).digest()


class RunRead:
    """One request's read of one run."""

    def __init__(self, limits: ReadLimits, offset: int, limit: int | None) -> None:
        self._limits = limits
        self._budget = _ReadBudget(limits)
        self.paged = limit is not None or offset > 0
        self._start = offset
        self._stop = sys.maxsize if limit is None else offset + limit
        self._offset = offset
        self._limit = limit
        #: The most a paged read takes from the files, and what is left of it.
        self._run_bytes = limits.max_bytes * PAGED_READ_FACTOR
        self._run_bytes_left = self._run_bytes
        #: How many records each list of the run holds.
        self.totals: dict[str, int] = {}

    def page(self) -> dict[str, Any]:
        """The ``page`` object of a paged run detail, once the run has been read."""
        return {
            "offset": self._offset,
            "limit": self._limit,
            "totals": {name: self.totals[name] for name in _PAGED_LISTS},
        }

    def check_size(self, capsule_dir: Path) -> None:
        """Refuse a run whose files are too large to read, before reading any of them."""
        size = 0
        for name in _RECORD_FILES:
            with _record_file(capsule_dir, name) as handle:
                if handle is not None:
                    size += os.fstat(handle.fileno()).st_size
        if self.paged:
            if size > self._run_bytes:
                raise ComparisonTooLargeError("run_bytes", self._run_bytes, size)
        elif size > self._limits.max_bytes:
            raise ComparisonTooLargeError("bytes", self._limits.max_bytes, size)

    def manifest(self, capsule_dir: Path, name: str) -> bytes:
        return self._budget.read_manifest(capsule_dir, name)

    def _lines(
        self, handle: BinaryIO, *, upto: int = sys.maxsize, again: bool = False
    ) -> Iterator[bytes]:
        """The non-blank lines of the first *upto* bytes, none over the limit.

        Lines are split as ``bytes.splitlines`` does.
        """
        most = self._limits.max_bytes
        parts: list[bytes] = []
        size = 0
        while chunk := handle.read(min(_CHUNK, upto)):
            upto -= len(chunk)
            # Counted as read too, as a file may still be growing.
            if not self.paged:
                self._budget.take_bytes(len(chunk))
            elif not again:
                self._run_bytes_left -= len(chunk)
                if self._run_bytes_left < 0:
                    raise ComparisonTooLargeError("run_bytes", self._run_bytes)
            for part in chunk.splitlines(keepends=True):
                parts.append(part)
                size += len(part)
                if part.endswith((b"\n", b"\r")):
                    # Stripped before joining, so a long line is not copied twice.
                    parts[-1] = part.rstrip(b"\r\n")
                    line = b"".join(parts)
                    parts, size = [], 0
                    if len(line) > most:
                        raise ComparisonTooLargeError("bytes", most)
                    if line.strip():
                        held = [line]
                        del line
                        yield held.pop()  # the reader is then the line's only holder
                elif size > most:
                    raise ComparisonTooLargeError("bytes", most)
        line = b"".join(parts)
        parts = []
        if line.strip():
            held = [line]
            del line
            yield held.pop()

    def hold(self, handle: BinaryIO, *, call_file: bool) -> None:
        """Count one record file against the limits, keeping nothing of it."""
        for line in self._lines(handle):
            if call_file:
                self._budget.take_records(1)
            self._budget.check_line(line)

    def _keep(self, line: bytes) -> dict[str, Any] | None:
        """Parse a line whose record goes into the response."""
        if self.paged:
            self._budget.take_bytes(len(line))
        self._budget.check_line(line)
        return _parse(line)

    def records(self, capsule_dir: Path, name: str) -> tuple[list[dict[str, Any]], int]:
        """The records of *name* that are asked for, and the lines skipped."""
        out: list[dict[str, Any]] = []
        total = skipped = 0
        with _record_file(capsule_dir, name) as handle:
            for line in () if handle is None else self._lines(handle):
                if name in (_MODEL_CALLS, _TOOL_CALLS) and not self.paged:
                    self._budget.take_records(1)
                wanted = self._start <= total < self._stop
                if wanted:
                    record = self._keep(line)
                else:
                    self._budget.check_dropped_line(line)
                    record = _parse(line)
                if record is None:
                    skipped += 1
                    continue
                total += 1
                if wanted:
                    out.append(record)
        if name in _LIST_OF:
            self.totals[_LIST_OF[name]] = total
        _log_skipped(capsule_dir, name, skipped)
        return out, skipped

    def model_calls(
        self, capsule_dir: Path
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        """Logical and transport records of the page, and the lines skipped.

        A record's role depends on the others, so for a page the file is read
        twice: once keeping of each record only what its role depends on, then
        for the page's records. The second read goes by line number, so both take
        the file as long as it was when the read began: what a running capture
        appends meanwhile is left for the next request.

        Raises:
            RunChangedError: the file was rewritten or replaced while it was read.
        """
        if not self.paged:
            records, skipped = self.records(capsule_dir, _MODEL_CALLS)
            return *split_model_calls(records), skipped
        logical: list[dict[str, Any]] = []
        transport: list[dict[str, Any]] = []
        lines_of: list[int] = []  # the line of each record
        slim: list[dict[str, Any]] = []
        skipped = 0
        totals = [0, 0]  # logical, transport
        with _record_file(capsule_dir, _MODEL_CALLS) as handle:
            if handle is not None:
                first = os.fstat(handle.fileno())
                end = _end_digest(handle, first.st_size)
                skipped = self._first_read(handle, first.st_size, lines_of, slim)
                wanted: dict[int, list[dict[str, Any]]] = {}
                for number, role in zip(lines_of, classify_model_calls(slim), strict=True):
                    which = 0 if role.counts else 1
                    if self._start <= totals[which] < self._stop:
                        wanted[number] = logical if role.counts else transport
                    totals[which] += 1
                del slim
                if wanted:
                    self._second_read(handle, wanted, first.st_size)
                    _check_only_appended(capsule_dir / _MODEL_CALLS, handle, first, end)
        self.totals["model_calls"], self.totals["transport_model_calls"] = totals
        _log_skipped(capsule_dir, _MODEL_CALLS, skipped)
        return logical, transport, skipped

    def _first_read(
        self, handle: BinaryIO, size: int, lines_of: list[int], slim: list[dict[str, Any]]
    ) -> int:
        """Fill *lines_of* and *slim* from the first *size* bytes; the lines skipped.

        A method of its own so that no line or record is still held when the second
        read starts: the last of each would otherwise stay a record's size above it.
        """
        skipped = 0
        number = -1
        # Not ``enumerate``: it keeps the last item it gave until it gives the next.
        for line in self._lines(handle, upto=size):
            number += 1
            # Bounds what is held of every record, so of the file not the page.
            self._budget.take_records(1)
            self._budget.check_dropped_line(line)
            record = _parse(line)
            del line  # not held while the projection is built
            if record is None:
                skipped += 1
                continue
            lines_of.append(number)
            slim.append(role_projection(record))
        return skipped

    def _second_read(
        self, handle: BinaryIO, wanted: dict[int, list[dict[str, Any]]], size: int
    ) -> None:
        handle.seek(0)
        last = max(wanted)
        for number, line in enumerate(self._lines(handle, upto=size, again=True)):
            into = wanted.get(number)
            if into is not None and (record := self._keep(line)) is not None:
                into.append(record)
            if number == last:
                return


def check_run(capsule_dir: Path, limits: ReadLimits) -> None:
    """Refuse a run over *limits* before a reader that loads it whole is given it.

    The run is held to what an unpaged run detail counts. Its files are read a line
    at a time and nothing is parsed or kept. A file that cannot be read counts as
    nothing: the reader reports it. This checks the files as they stand, so what a
    running capture appends afterwards is not held to the limits.

    Raises:
        ComparisonTooLargeError: the run exceeds one of *limits*.
    """
    read = RunRead(limits, 0, None)
    # From the sizes alone, to refuse early; the bytes read below are counted too.
    with suppress(OSError):
        read.check_size(capsule_dir)
    for name in ("capsule.yaml", "env.lock"):
        with suppress(OSError, CapsuleEntryError):
            read.manifest(capsule_dir, name)
    for name in _RECORD_FILES:
        with suppress(OSError), _record_file(capsule_dir, name) as handle:
            if handle is not None:
                read.hold(handle, call_file=name in (_MODEL_CALLS, _TOOL_CALLS))


def check_lineage(capsule_dir: Path, limits: ReadLimits, *, manifest: bool) -> None:
    """:func:`check_run` for a reader of ``lineage.jsonl`` alone.

    The run's other record files are not counted: such a reader never loads them.
    *manifest* holds ``capsule.yaml`` to its limit, for a reader that loads it too.

    Raises:
        ComparisonTooLargeError: a file exceeds one of *limits*.
    """
    read = RunRead(limits, 0, None)
    if manifest:
        with suppress(OSError, CapsuleEntryError):
            read.manifest(capsule_dir, "capsule.yaml")
    with suppress(OSError), _record_file(capsule_dir, "lineage.jsonl") as handle:
        if handle is not None:
            _refuse_oversize(handle, "lineage.jsonl", limits)
            read.hold(handle, call_file=False)


def check_files(capsule_dir: Path, limits: ReadLimits, names: Iterable[str]) -> None:
    """Hold each named capsule file to *limits*, for a reader that loads it whole.

    Each file is counted on its own: ``capsule.yaml`` against the manifest limit, a
    ``.jsonl`` file a line at a time (the record limit counts its lines), any other
    file as one document. Nothing is kept. A file that is missing or cannot be read
    counts as nothing: the reader reports it. Of a linked file only the size of its
    target is checked. For a reader of many runs *capsule_dir* may be their parent
    directory, and a name ``<run>/capsule.yaml``.

    Raises:
        ComparisonTooLargeError: a file exceeds one of *limits*; ``file`` names it.
    """
    for name in names:
        try:
            _check_file(capsule_dir, name, limits)
        except ComparisonTooLargeError as exc:
            raise ComparisonTooLargeError(
                exc.measure, exc.limit, exc.found, file=name
            ) from exc


def _check_file(capsule_dir: Path, name: str, limits: ReadLimits) -> None:
    if PurePosixPath(name).name == "capsule.yaml":
        with suppress(OSError, CapsuleEntryError):
            RunRead(limits, 0, None).manifest(capsule_dir, name)
        return
    with suppress(OSError):  # follows a link, as some readers do
        size = (capsule_dir / name).stat().st_size
        if size > limits.max_bytes:
            raise ComparisonTooLargeError("bytes", limits.max_bytes, size)
    if name.endswith(".jsonl"):
        with suppress(OSError), _record_file(capsule_dir, name) as handle:
            if handle is not None:
                RunRead(limits, 0, None).hold(handle, call_file=True)
        return
    with suppress(OSError, CapsuleEntryError):
        read_bounded_file(capsule_dir, name, limits)


def _refuse_oversize(handle: BinaryIO, name: str, limits: ReadLimits) -> None:
    """Refuse an open file over the byte limit from its size, before reading it."""
    size = os.fstat(handle.fileno()).st_size
    if size > limits.max_bytes:
        raise ComparisonTooLargeError("bytes", limits.max_bytes, size, file=name)


def read_bounded_file(capsule_dir: Path, name: str, limits: ReadLimits) -> bytes:
    """A capsule file that is parsed whole, within the byte, value and depth limits.

    Raises:
        FileNotFoundError: there is no such file.
        CapsuleEntryError: it is a link or not a regular file.
        ComparisonTooLargeError: it is over a limit.
    """
    most = limits.max_bytes
    with open_capsule_file(capsule_dir, name, operation=_OPERATION) as handle:
        _refuse_oversize(handle, name, limits)
        # One byte more, as the file may still be growing.
        data = handle.read(-1 if most == sys.maxsize else most + 1)
    budget = _ReadBudget(limits)
    budget.take_bytes(len(data))
    budget.check_line(data)
    return data


def bounded_model_calls(
    capsule_dir: Path, limits: ReadLimits, *, required: bool = False
) -> list[dict[str, Any]]:
    """Every record of the run's ``model-calls.jsonl``, held to *limits* as it is read.

    A file that is absent, linked or unreadable has none. With *required*, a
    failed read raises instead (the caller has checked that the file opens).

    Raises:
        ComparisonTooLargeError: the file exceeds one of *limits*.
    """
    try:
        with _record_file(capsule_dir, _MODEL_CALLS) as handle:
            if handle is None:
                return []
            _refuse_oversize(handle, _MODEL_CALLS, limits)
        return RunRead(limits, 0, None).records(capsule_dir, _MODEL_CALLS)[0]
    except OSError as exc:
        if required:
            raise
        _log.warning(
            "capsule_file_not_read",
            extra={"capsule": str(capsule_dir), "file": _MODEL_CALLS, "reason": str(exc)},
        )
        return []


def _check_only_appended(
    path: Path, handle: BinaryIO, first: os.stat_result, end: bytes
) -> None:
    """Raise unless the file at *path* is the one *first* describes, or that and more."""
    try:
        now = os.lstat(path)
    except OSError as exc:
        raise RunChangedError(path.name) from exc
    if (
        now.st_ino != first.st_ino
        or now.st_size < first.st_size
        or (now.st_size == first.st_size and now.st_mtime_ns != first.st_mtime_ns)
        or _end_digest(handle, first.st_size) != end
    ):
        raise RunChangedError(path.name)


def _log_skipped(capsule_dir: Path, name: str, skipped: int) -> None:
    if skipped:
        _log.warning(
            "capsule_jsonl_lines_skipped",
            extra={"capsule": str(capsule_dir), "file": name, "count": skipped},
        )
