"""The unfinished end of a workload's output: noted while it is read, removed at the end.

A stream cut at the capture cap, or one a stopped workload was still writing, can end in
part of a value, which matches no rule. Cutting before the scan would change what the
scanner, the maskers and ``--pii-subject`` see and decide, so the stored stream stays as
it is until they have all run:

1. While the runner holds the bytes past the cap (never stored), it notes how long the
   end is that belongs to a value or token not finished at the cap (:func:`note_stream`).
2. Every stage runs unchanged.
3. Before the proof and the digests are written, that end is removed
   (:func:`remove_partial_tails`). Where a stage rewrote part of it, the file is cut back
   to where its line began, found by an unchanged line before it. Bytes are only removed.

Operator maskers see one line at a time and cannot say what they would match, so with
maskers or ``--pii-subject`` the noted end is the whole unfinished line.
"""
from __future__ import annotations

import hashlib
import logging
import mmap
import os
import re
import stat
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import CapsuleEntryError, open_capsule_file, replace_capsule_file

logger = logging.getLogger(__name__)

#: Bytes read past the cap, never stored, so a value that crosses it is seen whole.
LOOKAHEAD_BYTES = 64 * 1024
#: How far back a token or line is followed; a longer one loses this much of its end.
_WINDOW_BYTES = 64 * 1024
#: Places at the end of a stream tried as the start of one value of the run.
_MAX_TRIES = 64
#: A shorter value of the run is too common a string to cut around.
_MIN_VALUE_BYTES = 4
_SPACE = b" \t\r\n\f\v"
_OPERATION = "the removal of an unfinished output end"
_COPY_BYTES = 1 << 20
_NOTE_MARK = b"[novafabric] "
#: Lines before the unfinished one tried as the unchanged text a cut is found by.
_ANCHOR_LINES = 64
#: How far before the end of a rewritten file that text is looked for.
_ANCHOR_SEARCH_BYTES = 4 << 20
_LINE_BREAK = re.compile(rb"\r\n|\r|\n")
#: The markers that can stand for several lines; every other rewrite stays on its line.
_SPANNING_MARKS = (b"[REDACTED:private-key", b"[REDACTED:scan-limit")


@dataclass(frozen=True)
class _StreamEnd:
    #: Bytes of the stored stream that the workload wrote; capture's own lines follow.
    length: int
    #: Set for a stream cut at the cap: how many of the last of those are unfinished.
    capped: int | None = None
    #: The read failed, so the stream ends wherever that happened.
    failed: bool = False


@dataclass
class OutputWatch:
    """What one run's runner saw at the end of each output stream."""

    command: Sequence[str] = ()
    extra_env: Mapping[str, str] = field(default_factory=dict)
    whole_lines: bool = False
    _ends: dict[str, _StreamEnd] = field(default_factory=dict)

    def partial_tails(
        self, stored: Mapping[str, bytes], *, stopped: bool
    ) -> dict[str, tuple[int, int]]:
        """``{stream: (end, length)}``: the last *length* > 0 bytes before *end* of
        ``stored[stream]`` are to be removed. A stream under the cap has such an end
        only when the workload was *stopped* or its read failed."""
        tails: dict[str, tuple[int, int]] = {}
        for stream, noted in self._ends.items():
            end = noted.length
            if len(stored.get(stream, b"")) < end:  # an interrupted read stored nothing
                continue
            if noted.capped is not None:
                length = noted.capped
            elif stopped or noted.failed:
                before = stored[stream][max(0, end - 2 * _WINDOW_BYTES) : end]
                length = self.partial_length(before)
            else:
                continue
            if length:
                tails[stream] = (end, length)
        return tails

    def partial_length(self, data: bytes, ahead: bytes = b"") -> int:
        """How many of the last bytes of *data* may belong to a value that *data* does not
        hold whole. *ahead* is what the workload wrote next, as far as it was read."""
        before = data[-2 * _WINDOW_BYTES :]
        try:
            return len(before) - _unfinished_from(
                before + ahead, len(before), self._values(), self.whole_lines
            )
        except Exception:  # noqa: BLE001 -- the workload's result must not depend on this
            logger.warning("could not search the end of an output; it is not kept",
                           exc_info=True)
            return len(before)

    def _values(self) -> tuple[bytes, ...]:
        """The run's secret flag values and ``extra_env`` values, as a program prints them."""
        from novafabric.capture.secrets import _mask_flag_values  # noqa: PLC0415

        _, found, leaves = _mask_flag_values(self.command, "mask")
        values: list[str] = [*(value for value, _ in found), *leaves]
        values += [value.strip("\"'") for value in values]
        values += self.extra_env.values()
        encoded = map(_as_bytes, values)
        return tuple({value for value in encoded if len(value) >= _MIN_VALUE_BYTES})


def _as_bytes(value: str) -> bytes:
    """*value* as the program may print it; any string encodes, lone surrogates too."""
    try:
        return value.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:
        return value.encode("utf-8", "surrogatepass")


_WATCH: ContextVar[OutputWatch | None] = ContextVar("nf_output_watch", default=None)


@contextmanager
def watch_output(
    command: Sequence[str], extra_env: Mapping[str, str], *, whole_lines: bool
) -> Iterator[OutputWatch]:
    """Collect what the runner notes about the streams it reads inside this block."""
    watch = OutputWatch(command, extra_env, whole_lines)
    token = _WATCH.set(watch)
    try:
        yield watch
    finally:
        _WATCH.reset(token)


def note_stream(
    stream: str, data: bytes, ahead: bytes = b"", *, capped: bool = False, failed: bool = False
) -> None:
    """A runner read *data*, which it will store, as *stream*; no-op outside a capture.

    *capped*: there was more than *data*, and *ahead* holds the start of it.
    """
    watch = _WATCH.get()
    if watch is not None:
        watch._ends[stream] = _StreamEnd(
            len(data), watch.partial_length(data, ahead) if capped else None, failed
        )


def _after_break(data: bytes | mmap.mmap, floor: int, stop: int) -> int:
    """The index after the last line break in ``data[floor:stop]``, or *floor*."""
    after = data.rfind(b"\n", floor, stop) + 1 or floor
    return data.rfind(b"\r", after, stop) + 1 or after


def _secret_spans(data: bytes) -> list[tuple[int, int, str]]:
    """``(start, end, rule id)`` in bytes of what the built-in rules match in *data*."""
    from novafabric.capture.secrets import _RULES, _matches  # noqa: PLC0415

    # surrogateescape: any bytes decode, and every offset maps back exactly.
    text = data.decode("utf-8", "surrogateescape")
    matches = _matches(text, _RULES)
    offsets: dict[int, int] = {}
    done = byte = 0
    for at in sorted({point for match in matches for point in match[:2]}):
        byte += len(text[done:at].encode("utf-8", "surrogateescape"))
        offsets[at], done = byte, at
    return [(offsets[match[0]], offsets[match[1]], str(match[2]["id"])) for match in matches]


def _unfinished_from(
    data: bytes, limit: int, values: tuple[bytes, ...], whole_lines: bool
) -> int:
    """Where the unfinished end of ``data[:limit]`` begins; *limit* when there is none.
    ``data[limit:]`` is the lookahead."""
    floor = max(0, limit - _WINDOW_BYTES)
    start = limit
    if whole_lines:
        start = _after_break(data, floor, limit)
    elif limit and data[limit - 1] not in _SPACE and (
        limit == len(data) or data[limit] not in _SPACE
    ):
        start = max(data.rfind(bytes((space,)), floor, limit) + 1 for space in _SPACE) or floor

    # A match that begins earlier and reaches into the end takes the end with it. A
    # private key still being written ends before the line break it was stopped after.
    for begin, end, rule in sorted(_secret_spans(data), reverse=True):
        unclosed = limit == len(data) and rule == "private-key" and not data[end:].strip()
        if begin < start and (end > start or unclosed):
            start = begin

    moved = True
    while moved:
        moved = False
        for value in values:
            at = data.find(value, max(0, start - len(value) + 1), start + len(value) - 1)
            if 0 <= at < start:
                start, moved = at, True
    # A value the data ends in the middle of: the workload was stopped while writing it.
    for value in values:
        at = max(0, len(data) - len(value) + 1)
        for _ in range(_MAX_TRIES):
            at = data.find(value[:_MIN_VALUE_BYTES], at)
            if at < 0 or at >= start or value.startswith(data[at:]):
                break
            at += 1
        # Out of tries: nothing before `at` begins a value, so cutting there is safe.
        if 0 <= at < start:
            start = at
    return start


def _own_lines_start(kept: mmap.mmap, own: bytes) -> int | None:
    """Where the lines capture appended to a stream (*own*) begin in the finished file;
    None when the file no longer is that stream."""
    if kept[len(kept) - len(own) :] == own:
        return len(kept) - len(own)
    marks = own.count(_NOTE_MARK)  # a masker rewrote one of those lines
    if not marks:
        return None
    at = len(kept)
    for _ in range(marks):
        at = kept.rfind(_NOTE_MARK, 0, at)
        if at < 0:
            return None
    return max(0, at - own.find(_NOTE_MARK))


def _lines_back(data: bytes | mmap.mmap, at: int, lines: int) -> int:
    """*at*, moved back over the unfinished last line and ``lines - 1`` whole ones."""
    for step in range(lines):
        if not at:
            break
        at = _after_break(data, 0, at - 1 if step else at)
    return at


def _same_prefix(kept: mmap.mmap, stored: bytes, length: int) -> bool:
    return length <= len(kept) and all(
        kept[at : min(at + _COPY_BYTES, length)] == stored[at : min(at + _COPY_BYTES, length)]
        for at in range(0, length, _COPY_BYTES)
    )


def _collapses(data: bytes, after: int = 0) -> bool:
    """Whether a built-in rule replaces something spanning lines that ends past *after*."""
    return any(
        stop > after and _LINE_BREAK.search(data[begin:stop].rstrip(b"\r\n"))
        for begin, stop, _ in _secret_spans(data)
    )


def _line_after(kept: mmap.mmap, at: int, text: bytes) -> int | None:
    """The end of the last line of ``kept[:at]`` that is *text*, as it was written or as a
    stage that decoded the file wrote it back."""
    floor = max(0, at - _ANCHOR_SEARCH_BYTES)
    for form in (text, text.decode("utf-8", "replace").encode("utf-8")):
        stop = at
        while (found := kept.rfind(form, floor, stop)) >= 0:
            if not found or kept[found - 1] in b"\r\n":
                return found + len(form)
            stop = found + len(form) - 1
    return None


def _anchored_cut(
    kept: mmap.mmap, at: int, stored: bytes, line: int, end: int
) -> tuple[int, int] | None:
    """``(cut, removed)`` found by an unchanged line before ``stored[line:end]``, which
    holds whatever the stages turned lines into before or after it; None without one."""
    floor = max(0, line - _WINDOW_BYTES)
    before = stored[floor:line].splitlines(keepends=True)
    if floor:
        del before[:1]  # may be half a line
    # Such a line must not be one of the removed ones, or it could be found among them.
    unfinished = set(stored[line:end].splitlines())
    stop = line
    for between, text in enumerate(reversed(before[-_ANCHOR_LINES:])):
        start = stop - len(text)
        if text.strip() and text.rstrip(b"\r\n") not in unfinished:
            cut = _line_after(kept, at, text)
            if cut is not None:
                # The rewritten lines after it go too only if they cannot be counted.
                if between and _collapses(stored[start:line]):
                    return cut, end - stop
                for _ in range(between):
                    following = _LINE_BREAK.search(kept, cut, at)
                    cut = following.end() if following else cut
                return cut, end - line
        stop = start
    return None


def _line_start(data: mmap.mmap, at: int) -> int:
    """Where the last line of ``data[:at]`` starts; its own line break is part of it."""
    for byte in b"\n\r":
        if at and data[at - 1] == byte:
            at -= 1
    return _after_break(data, 0, at)


def _cut_marked(kept: mmap.mmap, at: int, unfinished: set[bytes]) -> int:
    """The least to remove when no line before the cut survived: the last line, and before
    it only removed lines and the markers that stand for several."""
    cut = _line_start(kept, at)
    while cut:
        start = _line_start(kept, cut)
        text = kept[start:cut].rstrip(b"\r\n")
        if not (text.strip() and text in unfinished) and not any(
            mark in text for mark in _SPANNING_MARKS
        ):
            break
        cut = start
    return cut


def _cut_point(
    kept: mmap.mmap, at: int, stored: bytes, end: int, length: int
) -> tuple[int, int]:
    """``(cut, removed)``: keep ``kept[:cut]`` of the content ``kept[:at]``; *removed*
    bytes of what the workload wrote are thereby gone."""
    tail = stored[end - length : end]
    # As it was, or as a stage that rewrote something else in the file wrote it back.
    for form in (tail, tail.decode("utf-8", "replace").encode("utf-8")):
        if at >= len(form) and kept[at - len(form) : at] == form:
            return at - len(form), length
    # A stage rewrote part of it: back to where its line began. Lines of the rewritten
    # file are not counted unless each is still one line: a key becomes one marker.
    line = _after_break(stored, 0, end - length)
    if line <= at and _same_prefix(kept, stored, line):
        return line, end - line
    anchored = _anchored_cut(kept, at, stored, line, end)
    if anchored is not None:
        return anchored
    window = max(0, end - 2 * _WINDOW_BYTES)
    if _collapses(stored[window:end], line - window):
        return _cut_marked(kept, at, set(stored[line:end].splitlines())), end - line
    lines = tail.count(b"\n") + tail.count(b"\r") + 1
    return _lines_back(kept, at, lines), end - line


def _recounted(own: bytes, stream: str, removed: int) -> bytes:
    """*own* with *removed* more bytes in the line that says how many were not kept."""
    note = rb"(\[novafabric\] )(\d+)( byte\(s\) of " + stream.encode() + rb" not kept)"
    return re.sub(note, lambda m: m[1] + str(int(m[2]) + removed).encode() + m[3], own, count=1)


def _remove_tail(
    capsule_dir: Path, stream: str, stored: bytes, end: int, length: int
) -> str | None:
    """Remove the noted end from ``outputs/<stream>.txt``; its new digest, or None when
    there was nothing to remove."""
    ref = f"outputs/{stream}.txt"
    try:
        handle = open_capsule_file(capsule_dir, ref, operation=_OPERATION)
    except (FileNotFoundError, CapsuleEntryError, IsADirectoryError, NotADirectoryError):
        return None  # dropped by the scan, or no regular file: nothing was rewritten
    with handle:
        info = os.fstat(handle.fileno())
        if not info.st_size:
            return None
        # Mapped, not read: the file can be as large as the cap.
        with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as kept:
            at = _own_lines_start(kept, stored[end:])
            if at is None:
                return None
            cut, removed = _cut_point(kept, at, stored, end, length)
            if cut == at:
                return None
            own = _recounted(kept[at:], stream, removed)
            digest = hashlib.sha256()

            def chunks() -> Iterator[bytes]:
                for start in range(0, cut, _COPY_BYTES):
                    yield kept[start : min(start + _COPY_BYTES, cut)]
                yield own

            def hashed() -> Iterator[bytes]:
                for chunk in chunks():
                    digest.update(chunk)
                    yield chunk

            replace_capsule_file(
                capsule_dir, ref, hashed(), operation=_OPERATION,
                file_mode=stat.S_IMODE(info.st_mode),
            )
    return "sha256:" + digest.hexdigest()


def remove_partial_tails(
    capsule_dir: Path,
    proof: dict[str, Any],
    stored: Mapping[str, bytes],
    tails: Mapping[str, tuple[int, int]],
) -> dict[str, Any]:
    """Remove the ends :meth:`OutputWatch.partial_tails` named, once every stage has run,
    and return the proof with the digests of the files as they are now.

    *stored* holds each stream as it was first written. A file a stage withheld or
    dropped is left as that stage left it.
    """
    from novafabric.capture.secrets import _withheld_digest, recompute_chain_hash  # noqa: PLC0415

    withheld = {
        error.get("target_ref")
        for error in proof.get("masker_errors", [])
        if error.get("action_taken") == "drop"
    }
    digests: dict[str, str] = {}
    for stream, (end, length) in tails.items():
        ref = f"outputs/{stream}.txt"
        if ref in withheld:
            continue
        digest = _remove_tail(capsule_dir, stream, stored[stream], end, length)
        if digest is not None:
            digests[ref] = digest
    if not digests:
        return proof
    targets = [
        # The before-digest covers the removed bytes, so it could be used to guess them.
        {
            **target,
            "hash_before_redaction": _withheld_digest(target["hash_before_redaction"]),
            "hash_after_redaction": digests[target["ref"]],
        }
        if target["ref"] in digests
        else target
        for target in proof.get("targets", [])
    ]
    return recompute_chain_hash({**proof, "targets": targets})
