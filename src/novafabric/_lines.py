"""Split text into lines where a file ends them, and nowhere else.

``str.splitlines`` also ends a line at U+2028, U+2029, U+0085 and other characters
that a JSON string may hold unescaped, so it cuts a JSONL record in two and both
halves are then dropped or refused. Use this to read JSONL (and SSE) text.
``bytes.splitlines`` does not have the problem.
"""

from __future__ import annotations

import re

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
