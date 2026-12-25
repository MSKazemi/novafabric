"""Split text into lines where a file ends them, and nowhere else.

``str.splitlines`` also ends a line at U+2028, U+2029, U+0085 and other characters
that a JSON string may hold unescaped, so it cuts a JSONL record in two and both
halves are then dropped or refused. Use this to read JSONL (and SSE) text.
``bytes.splitlines`` does not have the problem.

:func:`iter_bounded_lines` reads a file of records line by line without holding a line
that is over a limit.
"""

from __future__ import annotations

import json
import re
from typing import IO, Any, Iterator

_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+\Z")

#: The longest line read as one JSONL record by the readers that bound it.
MAX_JSONL_LINE_BYTES = 16 * 1024 * 1024
_DRAIN_BYTES = 64 * 1024


def iter_bounded_lines(handle: IO[bytes], max_bytes: int) -> Iterator[tuple[int, bytes | None]]:
    """``(line_no, line)`` for each line of *handle*, read one line at a time.

    A line longer than *max_bytes*, its ``\n`` not counted, is read past without being
    held and yields ``None``.
    """
    line_no = 0
    while raw := handle.readline(max_bytes + 1):
        line_no += 1
        # Not "ends with \n": a ZIP member's readline may pass the size asked for by a
        # few hundred bytes, and so return a whole line that is over the limit.
        if len(raw) - raw.endswith(b"\n") <= max_bytes:
            yield line_no, raw
            continue
        while raw and not raw.endswith(b"\n"):
            raw = handle.readline(_DRAIN_BYTES)
        yield line_no, None


def cut_text(text: str, most: int) -> str:
    """*text*, or its first *most* characters and a note that says it is cut."""
    if len(text) <= most:
        return text
    return f"{text[:most]} … [cut: the first {most:,} of {len(text):,} characters]"


def split_lines(text: str, *, keepends: bool = False) -> list[str]:
    """Like ``str.splitlines``, but only ``\\n``, ``\\r\\n`` and ``\\r`` end a line."""
    lines = _LINE.findall(text)
    return lines if keepends else [line.rstrip("\r\n") for line in lines]


def parse_jsonl_text(text: str) -> tuple[list[tuple[int, dict[str, Any]]], int]:
    """Records of JSONL text with their line numbers, and how many lines were skipped.

    A non-blank line that is not JSON, or JSON that is not an object, is skipped
    and counted. This is the one definition of "skipped": the commands that warn
    about lines they left out count with it, and ``nova diff --graph-shape`` reports
    the count so a shape built over partial records is never certified (ADR-0303
    Amendment 2).
    """
    records: list[tuple[int, dict[str, Any]]] = []
    skipped = 0
    for lineno, line in enumerate(split_lines(text), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except (ValueError, RecursionError):
            # RecursionError: nested deeper than the decoder allows -- malformed
            # like any other line, not a crash of the reader.
            skipped += 1
            continue
        if isinstance(record, dict):
            records.append((lineno, record))
        else:
            skipped += 1
    return records, skipped
