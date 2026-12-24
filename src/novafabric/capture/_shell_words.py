"""One word of a shell command line, as the program gets it.

Not a shell parser: it undoes quoting, and knows where a variable or a command stands.
Nothing is run or looked up. Every pattern is possessive, so a long line cannot backtrack.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# An open quote or bracket takes the rest.
BACKTICKS = r"`(?:\\.|[^`\\])*+(?:`|\\?\Z)"
_NESTED = r"\"(?:\\.|[^\"\\])*+\"|'[^']*+'|`(?:\\.|[^`\\])*+`|\\.|[^()\"'\\`]"
_PARENS_0 = rf"(?:{_NESTED})*+"
_PARENS_1 = rf"(?:{_NESTED}|\({_PARENS_0}\))*+"
_PARENS_2 = rf"(?:{_NESTED}|\({_PARENS_1}\))*+"
# ``$(...)``; nested deeper than this, or never closed, it takes the rest of the line.
SUBSTITUTION = rf"\$\({_PARENS_2}(?:\)|.*+)"
BRACED = (
    r"\$\{(?:\"(?:\\.|[^\"\\])*+\"|'[^']*+'|\\.|\$\{[^{}]*+\}|"
    + SUBSTITUTION
    + r"|[^{}\"'\\])*+(?:\}|.*+)"
)
#: A plain ``$VAR`` or ``${VAR}``.
VARIABLE = r"\$(?:[A-Za-z_][A-Za-z0-9_]*+|\{[A-Za-z_][A-Za-z0-9_]*+\}|[0-9@*#?!$\-])"

_EXPANDED = (
    rf"(?P<variable>{VARIABLE})|(?P<expansion>{SUBSTITUTION}|{BRACED}|{BACKTICKS})"
)
_UNQUOTED_RE = re.compile(
    r"'(?P<single>[^']*+)(?P<single_end>'?)"
    r"|\$'(?P<ansi>(?:\\.|[^'\\])*+)(?P<ansi_end>'?)"
    r"|(?P<open>\$?\")"
    r"|\\(?P<escaped>.)"
    rf"|{_EXPANDED}"
    r"|(?P<bare>[^\s;&|()<>\"'\\`$]++|[$\\])",
    re.DOTALL,
)
_IN_DOUBLE_QUOTES_RE = re.compile(
    rf"(?P<close>\")|\\(?P<escaped>[$`\"\\\n])|{_EXPANDED}|(?P<bare>[^\"\\`$]++|[$\\])",
    re.DOTALL,
)
_ANSI_PART_RE = re.compile(r"\\(?P<escaped>.)|(?P<bare>[^\\]++|\\)", re.DOTALL)
_ANSI_ESCAPES = {
    "\\": "\\", "'": "'", '"': '"', "?": "?", "a": "\a", "b": "\b", "e": "\x1b",
    "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
}
#: What stands in ``plain`` for a variable or a command: JSON takes it in a string and as
#: a number.
_STAND_IN = "0"


@dataclass(slots=True)
class ShellWord:
    """``plain`` is the word without its quoting; ``starts[i]`` and ``ends[i]`` say where
    its character *i* is written in the line.
    """

    start: int
    end: int = 0
    plain: str = ""
    starts: list[int] = field(default_factory=list)
    ends: list[int] = field(default_factory=list)
    #: The characters of ``plain`` that stand for a plain ``$VAR``.
    variables: set[int] = field(default_factory=set)
    #: Where a ``$(...)``, ``${...}`` or backtick expansion is written in the line.
    expansions: list[tuple[int, int]] = field(default_factory=list)
    #: False if a quote is never closed, or an escape was left as it is written.
    exact: bool = True


def read_shell_word(line: str, start: int, stop: int) -> ShellWord:
    """The word that begins at *start*; it is empty if none does."""
    word = ShellWord(start)
    parts: list[str] = []

    def written(first: int, last: int) -> None:
        parts.append(line[first:last])
        word.starts.extend(range(first, last))
        word.ends.extend(range(first + 1, last + 1))

    def stands_for(text: str, m: re.Match[str]) -> None:
        parts.append(text)
        word.starts.append(m.start())
        word.ends.append(m.end())

    pos = start
    quoted = False
    while (m := (_IN_DOUBLE_QUOTES_RE if quoted else _UNQUOTED_RE).match(line, pos, stop)):
        pos = m.end()
        kind = m.lastgroup
        if kind == "bare":
            written(*m.span("bare"))
        elif kind == "escaped":
            if m["escaped"] != "\n":  # else the line goes on
                stands_for(m["escaped"], m)
        elif kind == "variable":
            word.variables.add(len(word.starts))
            stands_for(_STAND_IN, m)
        elif kind == "expansion":
            word.expansions.append(m.span())
            stands_for(_STAND_IN, m)
        elif kind in ("open", "close"):
            quoted = not quoted
        elif kind == "single_end":
            written(*m.span("single"))
            word.exact &= bool(m["single_end"])
        else:
            word.exact &= bool(m["ansi_end"])
            for part in _ANSI_PART_RE.finditer(line, *m.span("ansi")):
                meant = _ANSI_ESCAPES.get(part["escaped"] or "")
                if meant is None:
                    word.exact &= part["escaped"] is None
                    written(*part.span())
                else:
                    stands_for(meant, part)
    word.exact &= not quoted
    word.end = pos
    word.plain = "".join(parts)
    return word
