"""Split text into lines where a file ends them, and nowhere else.

``str.splitlines`` also ends a line at U+2028, U+2029, U+0085 and other characters
that a JSON string may hold unescaped, so it cuts a JSONL record in two and both
halves are then dropped or refused. Use this to read JSONL (and SSE) text.
``bytes.splitlines`` does not have the problem.
"""

from __future__ import annotations

import json
import re
from typing import Any

_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+\Z")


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
