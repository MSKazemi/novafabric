"""Make an untrusted value safe to print inside one line of a text report.

Record ids and file paths come from capsule files, which a run (or whoever edited the
capsule) controls. Printed raw, a newline lets an id forge a line of the report (a fake
"No differences found."), an ESC starts a terminal control sequence, and a very long or
nested value floods the output. JSON output is unaffected: it carries the raw value.
"""

from __future__ import annotations

import unicodedata
from typing import Any

DEFAULT_LIMIT = 80
#: Evidence paths get more room than ids: a cut path hides which file was changed.
PATH_LIMIT = 240
_ELLIPSIS = "…"
#: Control, format (bidi overrides, zero-width), surrogate (cannot be encoded), private-use,
#: unassigned, and line/paragraph separators.
_REPLACED = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


def visible(value: Any) -> str:
    """``str(value)``, never cut, with each non-printable character spelled as its escape.

    For names the reader has to tell apart: ``one_line`` would show every one as ``?``.
    """
    return "".join(
        ch.encode("unicode_escape").decode("ascii")
        if unicodedata.category(ch) in _REPLACED
        else ch
        for ch in str(value)
    )


def one_line(value: Any, limit: int = DEFAULT_LIMIT) -> str:
    """``str(value)`` on one line: non-printable characters become ``?``, capped at ``limit``."""
    text = str(value)[: limit + 1]  # bound the work done on a huge value
    text = "".join(
        "?" if unicodedata.category(ch) in _REPLACED else ch for ch in text
    )
    return text if len(text) <= limit else text[: limit - 1] + _ELLIPSIS


#: Bidi embeddings, overrides and isolates: they reorder the text around them. The LRM
#: and RLM marks and the joiners stay, ordinary right-to-left text and emoji use them.
_BIDI_CONTROLS = frozenset(map(chr, (*range(0x202A, 0x202F), *range(0x2066, 0x206A))))


def printable(value: Any) -> str:
    """``str(value)`` that cannot drive the terminal; newlines and tabs are kept.

    Every other control character (ESC, the 8-bit CSI, a lone carriage return), bidi
    embedding, override or isolate, and lone surrogate is spelled as its escape, for
    example ``\\x1b``. CRLF becomes a newline. Text with none of these is returned unchanged.
    """
    return "".join(
        ch.encode("unicode_escape").decode("ascii")
        if ch in _BIDI_CONTROLS
        or (ch not in "\n\t" and unicodedata.category(ch) in ("Cc", "Cs"))
        else ch
        for ch in str(value).replace("\r\n", "\n")
    )
