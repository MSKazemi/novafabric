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
from collections.abc import Callable, Iterator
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


#: The console does not repeat a recorded text of a verdict past this.
VERDICT_CHARS = 300


def _each_text(record: Any, shown: Callable[[str], str]) -> Any:
    if isinstance(record, str):
        return shown(record)
    if isinstance(record, list):
        return [_each_text(item, shown) for item in record]
    if isinstance(record, dict):
        return {key: _each_text(item, shown) for key, item in record.items()}
    return record


def visible_verdict(record: Any) -> Any:
    """*record* with each text as a command prints it: escaped by :func:`visible`, whole."""
    return _each_text(record, visible)


def shown_verdict(record: Any) -> tuple[Any, bool]:
    """*record* with each text as the console shows it, and whether one of them was cut.

    Non-printable characters are escaped and the text is cut after
    :data:`VERDICT_CHARS`. Call it last: an escaped newline or tab, or a cut, can
    hide from the rules that clean a text what they would have removed.
    """
    cut = False

    def shown(value: str) -> str:
        nonlocal cut
        # Escaping never shortens, so this much decides the cut on a text of any size.
        text = visible(value[: VERDICT_CHARS + 1])
        if len(text) <= VERDICT_CHARS:
            return text
        cut = True
        return text[:VERDICT_CHARS] + "..."

    return _each_text(record, shown), cut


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
#: The blocks of the right-to-left scripts, without the ALM mark that is in one of them.
_RIGHT_TO_LEFT = re.compile(
    "[\u0590-\u061b\u061d-\u08ff\ufb1d-\ufdff\ufe70-\ufefc\U00010800-\U00010fff"
    "\U0001e800-\U0001efff]"
)
#: Characters that show nothing or a blank, each group with the visible characters it
#: belongs to and how near one must be. Fillers stand for a missing letter of a syllable,
#: and drawings in Braille are full of blanks.
_BLANKS = (
    ("\u115f\u1160", re.compile("[\u1100-\u115e\u1161-\u11ff\ua960-\ua97c\ud7b0-\ud7fb]"), 2),
    ("\u3164\uffa0", re.compile("[\u3131-\u3163\u3165-\u318e\uac00-\ud7a3\uffa1-\uffdc]"), 2),
    ("\u2800", re.compile("[\u2801-\u28ff]"), 200),
    (
        "".join(map(chr, range(0x1D173, 0x1D17B))),
        re.compile("[\U0001d100-\U0001d172\U0001d17b-\U0001d1ff]"),
        2,
    ),
    ("".join(map(chr, range(0x1BCA0, 0x1BCA4))), re.compile("[\U0001bc00-\U0001bc9f]"), 2),
)
#: Mongolian variation selectors, which pick the shape of the letter before them.
_MONGOLIAN_SELECTORS = "\u180b\u180c\u180d\u180f"
#: The three flags that Unicode recommends spelling with tag characters: England, Scotland
#: and Wales. Any other run of tags is text that nobody sees.
_TAG_FLAGS = "|".join(
    "\U0001f3f4" + "".join(chr(0xE0000 + ord(c)) for c in region) + "\U000e007f"
    for region in ("gbeng", "gbsct", "gbwls")
)
_CANDIDATE = re.compile(
    f"(?P<flag>{_TAG_FLAGS})"
    "|[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u2800\u3164\ufeff\uffa0\ufff0-\ufffb\U0001bca0-\U0001bca3"
    "\U0001d173-\U0001d17a\U000e0000-\U000e00ff\U000e01f0-\U000e0fff]"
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
        # Two in a row can be a stray copy; more, or one inside a left-to-right word, say
        # nothing about direction.
        if at >= 2 and not text[at - 2 : at].strip(_DIRECTION_MARKS):
            return False
        if _is_left_to_right(before) and _is_left_to_right(after):
            return False
        return _is_near(text, at, _RIGHT_TO_LEFT, 200)
    if ch in _MONGOLIAN_SELECTORS:
        return _is_letter(before, "MONGOLIAN")
    if ch == "\u180e":  # sets a final vowel apart from the word
        stem = text[at - 2 : at - 1] if before and before in _MONGOLIAN_SELECTORS else before
        return _is_letter(stem, "MONGOLIAN") and _is_letter(after, "MONGOLIAN")
    if ch in "\u17b4\u17b5":
        return _is_letter(before, "KHMER")
    if ch == "\u034f":  # keeps two marks of one letter in the order they were typed
        return any(c and unicodedata.combining(c) for c in (before, after))
    for blanks, visible_ones, reach in _BLANKS:
        if ch in blanks:
            return _is_near(text, at, visible_ones, reach)
    return False


def _is_left_to_right(ch: str) -> bool:
    return bool(ch) and ch not in _DIRECTION_MARKS and unicodedata.bidirectional(ch) == "L"


def _is_letter(ch: str, script: str) -> bool:
    return _script(ch) == script and unicodedata.category(ch) == "Lo"


def _is_near(text: str, at: int, wanted: re.Pattern[str], reach: int) -> bool:
    # A window: looking through the whole text for each of many characters takes n² time.
    return wanted.search(text, max(0, at - reach), at + reach + 1) is not None


def hidden_characters(text: str) -> Iterator[int]:
    """Where *text* holds a character that a reader cannot see but a model reads.

    Zero-width and other invisible format characters, bidi controls, tag characters, letters
    and symbols that show a blank, and runs of variation selectors or direction marks. Those
    that Persian, Arabic, Hindi, Thai, Korean, Mongolian and similar text or an emoji
    sequence needs are left out. Look-alike letters and comments are visible in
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


#: Any blank but the ordinary space, and the letters and symbols that print as a blank:
#: ``spell_hidden`` keeps some of these in text of their own script, but there one visible
#: character would let a long run of them through.
_OTHER_BLANK = (
    r"[^\S ]|[\u115f\u1160\u2800\u3164\uffa0\U00013441\U00013442\U00016fe4\U0001d159]"
)
_BLANK_LOOKING = re.compile(_OTHER_BLANK)
#: A blank that a reader may miss or that moves the text after it: also a space beside
#: another blank, or at an end.
_UNCLEAR_BLANK = re.compile(r"(?<!\S)\s|\s(?!\S)|" + _OTHER_BLANK)


def visible_text(value: Any) -> str:
    """``str(value)``, never cut, with all that a reader cannot see spelled as its escape.

    :func:`visible`, and the characters that show nothing or a blank. Ordinary spaces stay,
    so the caller has to keep a wrapped line from starting with a part of the value.
    """
    return _BLANK_LOOKING.sub(
        lambda m: m[0].encode("unicode_escape").decode("ascii"),
        visible(spell_hidden(str(value))),
    )


def question_text(value: Any) -> str:
    """``str(value)`` for a question the user answers, and for the lines above it.

    On one line and never cut, with every character that a reader cannot see spelled as its
    escape. So is a run of blanks: wrapped at the edge of the terminal, it could put words
    of the value at the start of a line, where they read like the command's own.
    """
    return _UNCLEAR_BLANK.sub(
        lambda m: "\\x20" if m[0] == " " else m[0].encode("unicode_escape").decode("ascii"),
        visible(spell_hidden(str(value))),
    )
