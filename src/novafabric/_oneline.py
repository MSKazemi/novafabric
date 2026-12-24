"""Make an untrusted value safe to print inside one line of a text report.

Record ids and file paths come from capsule files, which a run (or whoever edited the
capsule) controls. Printed raw, a newline lets an id forge a line of the report (a fake
"No differences found."), an ESC starts a terminal control sequence, and a very long or
nested value floods the output. JSON output is unaffected: it carries the raw value.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterator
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


#: Scripts whose ordinary spelling uses U+200C and U+200D: the first word of the Unicode
#: names of their letters and vowel signs.
_JOINING_SCRIPTS = frozenset(
    "ARABIC SYRIAC MANDAIC NKO MONGOLIAN DEVANAGARI BENGALI GURMUKHI GUJARATI ORIYA TAMIL "
    "TELUGU KANNADA MALAYALAM SINHALA TIBETAN MYANMAR KHMER BALINESE JAVANESE".split()
)
#: Scripts written without spaces, where U+200B marks where a line may break.
_UNSPACED_SCRIPTS = frozenset(("THAI", "LAO", "KHMER", "MYANMAR", "TIBETAN", "JAVANESE"))
_JOINERS = "\u200c\u200d"
#: The LRM, RLM and ALM marks: ordinary beside right-to-left text, pointless without any.
_DIRECTION_MARKS = "\u200e\u200f\u061c"
#: The three flags that Unicode recommends spelling with tag characters: England, Scotland
#: and Wales. Any other run of tags is text that nobody sees.
_TAG_FLAGS = "|".join(
    "\U0001f3f4" + "".join(chr(0xE0000 + ord(c)) for c in region) + "\U000e007f"
    for region in ("gbeng", "gbsct", "gbwls")
)
_CANDIDATE = re.compile(
    f"(?P<flag>{_TAG_FLAGS})"
    "|[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb"
    "\U000e0000-\U000e007f]"
    # One variation selector picks a glyph; a second one in a row can only carry data.
    "|(?<=[\ufe00-\ufe0f\U000e0100-\U000e01ef])[\ufe00-\ufe0f\U000e0100-\U000e01ef]"
)


def _script(ch: str) -> str:
    return unicodedata.name(ch, "").partition(" ")[0] if ch else ""


def _is_emoji(ch: str) -> bool:
    # By block as well: this Python may not know the newest emoji yet.
    return bool(ch) and (unicodedata.category(ch) == "So" or 0x1F000 <= ord(ch) <= 0x1FAFF)


def _is_ordinary(text: str, at: int) -> bool:
    """Is the invisible character at *at* one that its script or emoji needs?"""
    ch = text[at]
    before, after = text[at - 1 : at], text[at + 1 : at + 2]
    if ch in _JOINERS:
        if {_script(before), _script(after)} & _JOINING_SCRIPTS:
            return True
        base = text[at - 2 : at - 1] if before == "\ufe0f" else before
        return ch == "\u200d" and _is_emoji(base) and _is_emoji(after)
    if ch == "\u200b":
        return _script(before) in _UNSPACED_SCRIPTS and _script(after) in _UNSPACED_SCRIPTS
    if ch in _DIRECTION_MARKS:
        near = text[max(0, at - 200) : at + 200]  # a window, or many marks take n² time
        return any(
            unicodedata.bidirectional(c) in ("R", "AL")
            for c in near
            if c not in _DIRECTION_MARKS
        )
    return False


def hidden_characters(text: str) -> Iterator[int]:
    """Where *text* holds a character that a reader cannot see but a model reads.

    Zero-width and other invisible format characters, bidi controls, tag characters and
    runs of variation selectors. Those that Persian, Arabic, Hindi, Thai and similar text or
    an emoji sequence needs are left out. Look-alike letters and comments are visible in
    the source, so they are not looked for.
    """
    for match in _CANDIDATE.finditer(text):
        if match["flag"] is None and not _is_ordinary(text, match.start()):
            yield match.start()


def spell_hidden(text: str, *, as_json: bool = False) -> str:
    """*text* with each of its :func:`hidden_characters` spelled as an escape.

    *as_json* spells them as JSON does, so that JSON text still parses to the same value.
    """
    out, end = [], 0
    for at in hidden_characters(text):
        ch = text[at]
        spelled = json.dumps(ch)[1:-1] if as_json else ch.encode("unicode_escape").decode()
        out += [text[end:at], spelled]
        end = at + 1
    return "".join(out) + text[end:]
