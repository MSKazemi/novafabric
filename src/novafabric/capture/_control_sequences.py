r"""Terminal control sequences in scanned text, raw or written out as escapes.

Coloured and cursor-driven output puts sequences around and inside words. The
secret rules also match against a view of the text without them; :class:`View`
maps an offset of that view back to the text it was made from.

Covered:

* ``ESC`` sequences: CSI, the string sequences OSC/DCS/SOS/PM/APC with a BEL or
  ST terminator, and short sequences. ``ESC`` is raw, or written as ``\u001b``,
  ``\x1b``, ``\033``, or ``\e`` before one of ``[ ] ( ) \ P X ^ _ 7 8 = > c M``,
  also under further JSON encoding;
* the 8-bit CSI, raw or written ``\u009b`` / ``\x9b``, and the raw 8-bit OSC;
* lone control bytes 0x01-0x08, 0x0E-0x1F and DEL; written as text, only BEL and
  the two shift bytes;
* a backslash line continuation.

A second view also reads ``\/`` as ``/`` (:func:`views`). That is no sequence: it is not
counted to the limit.

Not covered, so a token split by one of these is not found: other written forms
(``\33``, caret ``^[``, ``\b``, ``\u0008``); other 8-bit bytes; a string
sequence whose body holds a tab, another control byte or a backslash, or is over
4096 characters; a CSI with more than 64 parameter characters; zero-width
characters; markup colouring; wrapping by carriage return or newline; backspace
overstrike; and, for the shape-only rules (no key prefix), a cursor movement
inside the token. A stray ``ESC`` directly before a key can take its first
letter.
"""

from __future__ import annotations

import io
import re
from array import array
from bisect import bisect_left, bisect_right

# A run of backslashes is bounded, not `\\+`: an unbounded one is quadratic on a
# long run. Eight is three rounds of JSON encoding.
_B = r"\\{1,8}"
# A backslash at the end of a line continues it (YAML, shell). Long YAML scalars
# are folded this way, inside a word or inside a written-out sequence.
_CONT = r"\\\r?\n[ \t]*"
_ESC = rf"(?:(?:\x1b|{_B}(?:u001[bB]|x1[bB]|033|e(?=[\[\]()\\PX^_78=>cM])))(?:{_CONT})?)"
_CSI = rf"(?:{_ESC}\[|\x9b|{_B}(?:u009[bB]|x9[bB]))"
_STRING_START = rf"(?:{_ESC}[\]PX^_]|\x9d)"
_BEL = rf"(?:\x07|{_B}(?:u0007|x07|007|a))"
_ST_WRITTEN = rf"{_B}(?:u001[bB]|x1[bB]|033|e)(?:{_CONT})?(?:\\\\){{1,4}}"
_ST = rf"(?:\x1b\\|\x9c|{_ST_WRITTEN}|{_B}(?:u009[cC]|x9[cC]))"
# The body of a string sequence: no control byte, and no backslash except an
# escaped quote or slash or a line continuation, so an unterminated one cannot
# run on. No two alternatives may match the same text, or a failed match takes
# exponential time: the continuation takes the tabs of the next line only, and
# the spaces after it are ordinary body characters. 8-bit introducers are left
# out so that a run of them is not rescanned from each one.
_BODY = r"(?:[^\x00-\x1f\x9b-\x9d\\]|\\[\"/]|\\\r?\n\t*){0,4096}"
_LONE = rf"[\x01-\x08\x0e-\x1f\x7f]|{_BEL}|{_B}(?:u000[eEfF]|x0[eEfF])"

# A first character of every sequence, and of an escaped slash.
_FILTER = r"(?=[\x01-\x08\x0e-\x1f\x7f\x9b\x9d\\])"
_SEQUENCES = (
    rf"{_STRING_START}{_BODY}(?:{_BEL}|{_ST})"
    rf"|{_CONT}"
    # A backslash is never a final byte: in written-out text it starts the next escape.
    # ``move``: the cursor goes elsewhere, so what follows is another word.
    rf"|(?P<short>(?P<move>{_CSI}(?:[0-?]|{_CONT}){{0,64}}[A-Hadef`])"
    rf"|{_CSI}(?:[0-?]|{_CONT}){{0,64}}[ -/]{{0,8}}[@-\[\]-~]"
    rf"|{_ST}"
    # Of the lower-case finals only those terminals use (c, n, o): a stray ESC
    # must not take the first letter of ``sk-`` or ``hf_`` with it.
    rf"|{_ESC}[0-Z^_`cno|}}~]"
    rf"|{_ESC}[ -/]{{1,4}}[0-\[\]-~]"
    rf"|{_ESC}"
    rf"|{_LONE})"
)
_SEQUENCE_RE = re.compile(rf"{_FILTER}(?:{_SEQUENCES})")
# The backslashes of `\/`, as PHP writes every slash. No terminal sequence: it does not count
# to the limit, and no rule reads through it. Only a view takes it out, so that a URL or a
# token written that way reads as one. Bounded, as :data:`_B` is.
_SLASHES_TOO_RE = re.compile(rf"{_FILTER}(?:{_SEQUENCES}|\\{{1,8}}+(?=/))")

#: The pattern of :data:`_SEQUENCE_RE` without its named groups, so that it can be
#: repeated inside another pattern (a rule that has to read through sequences).
SEQUENCE_PATTERN = _SEQUENCE_RE.pattern.replace("(?P<short>", "(?:").replace("(?P<move>", "(?:")


class View:
    """*text* without its control sequences; with *slashes*, also with ``\\/`` read as ``/``.

    The bookkeeping is kept in packed arrays: a text of control sequences back to
    back has one seam per few bytes, and a Python int and a list slot each cost
    more than the bytes they stand for.
    """

    def __init__(self, text: str, *, slashes: bool = False) -> None:
        self._source_text = text
        removed = _SLASHES_TOO_RE if slashes else _SEQUENCE_RE
        if removed.search(text) is None:
            # Nothing to remove: no copy of the text, and no bookkeeping.
            self.seams = self._moves = self._view_starts = array("q")
            self._text_starts = self._short_starts = self._short_ends = array("q")
            self.text = text
            return
        out = io.StringIO()
        #: View offsets at which something was removed, ascending.
        self.seams = array("q")
        #: The seams where a cursor movement was removed, ascending.
        self._moves = array("q")
        self._view_starts = array("q")
        self._text_starts = array("q")
        self._short_starts = array("q")
        self._short_ends = array("q")
        position = length = 0
        for match in removed.finditer(text):
            start = match.start()
            if start > position:
                out.write(text[position:start])
                self._view_starts.append(length)
                self._text_starts.append(position)
                length += start - position
            if not self.seams or self.seams[-1] != length:
                self.seams.append(length)
            position = match.end()
            if match.group("move") is not None and (not self._moves or self._moves[-1] != length):
                self._moves.append(length)
            if match.lastgroup == "short":
                self._short_starts.append(start)
                self._short_ends.append(position)
        if position < len(text):
            out.write(text[position:])
            self._view_starts.append(length)
            self._text_starts.append(position)
        self.text = out.getvalue() if self.seams else text

    def is_seam(self, offset: int) -> bool:
        index = bisect_left(self.seams, offset)
        return index < len(self.seams) and self.seams[index] == offset

    def seams_between(self, start: int, end: int) -> array[int]:
        """The seams strictly inside ``(start, end)``."""
        return self.seams[bisect_right(self.seams, start) : bisect_left(self.seams, end)]

    def moves_between(self, start: int, end: int) -> array[int]:
        """The cursor movements strictly inside ``(start, end)``."""
        return self._moves[bisect_right(self._moves, start) : bisect_left(self._moves, end)]

    def touches(self, start: int, end: int) -> bool:
        """Whether something was removed inside the span or right at either edge."""
        index = bisect_left(self.seams, start)
        return index < len(self.seams) and self.seams[index] <= end

    def past_sequence(self, start: int, end: int) -> int:
        """*start*, or the end of the short sequence it falls in, if the span goes on.

        Written out, a sequence (``[5C``, ``e7``, ``u009b31m``) is letters and
        digits a rule can take for the head of a key. A string sequence is not
        skipped this way: its body can carry a secret.
        """
        index = bisect_right(self._short_starts, start) - 1
        if index >= 0 and start < self._short_ends[index] < end:
            return self._short_ends[index]
        return start

    def _source(self, offset: int) -> int:
        index = bisect_right(self._view_starts, offset) - 1
        return self._text_starts[index] + (offset - self._view_starts[index])

    def span(self, start: int, end: int) -> tuple[int, int]:
        """The span of *text* from view character *start* to view character *end* - 1.

        A first ``/`` takes the backslashes before it: a marker after one would not be JSON.
        """
        first = self._source(start)
        if self.text[start] == "/":
            while first and self._source_text[first - 1] == "\\":
                first -= 1
        return first, self._source(end - 1) + 1


def views(text: str) -> list[View]:
    """The views of *text* to match in, those that differ from it.

    Without its control sequences and, where it writes ``\\/``, with that read as ``/`` too.
    Both: a rule that leaves a path or a URL alone would not read, in the second, every
    value that it reads in the first.
    """
    found = [View(text)]
    if "\\/" in text:
        found.append(View(text, slashes=True))
    return [view for view in found if view.seams]


def sequence_limit(text: str, start: int, end: int, limit: int) -> int | None:
    """Where the ``limit + 1``-th sequence of ``text[start:end]`` starts, else ``None``.

    Counts without keeping anything, and stops there: the work is bounded by the
    limit, not by the text.
    """
    for count, match in enumerate(_SEQUENCE_RE.finditer(text, start, end)):
        if count == limit:
            return match.start()
    return None


def has_sequence(text: str) -> bool:
    """Whether :data:`SEQUENCE_PATTERN` matches anywhere in *text*."""
    return _SEQUENCE_RE.search(text) is not None


def strip_sequences(text: str) -> str:
    return _SEQUENCE_RE.sub("", text)
