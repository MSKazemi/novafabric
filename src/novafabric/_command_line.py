"""Build a ``nova`` command line for a person to copy into a shell.

The rules are those of ``novaCommand`` in the dashboard (``ui/dashboard/src/lib/shell.ts``).
Every value is quoted, whoever wrote it: a run id or an asset name can come from an
untrusted capsule or client. ``nova`` reads a word that starts with ``-`` as an option
unless it follows ``--``, so when an argument starts so, the options go first, then
``--``, then all arguments. The value of an option needs nothing: the word after the
option is always its value.

A line is pasted into a terminal, which acts on a control character before the shell sees
the quotes around it, so such a character is written as an escape. A gap the reader did
not fill is quoted when more follows it, where the shell would take its ``>`` for a
redirection to the next word.

``tests/test_command_line_guard.py`` refuses a line with a value that is not built here.
"""

from __future__ import annotations

import os
import re
import shlex
import unicodedata
from collections.abc import Callable, Iterable, Sequence

#: A value. The leading ``~/`` of a path object stays open to the shell; that of a text
#: is quoted.
Word = str | os.PathLike[str]
#: ``--flag``, ``(--flag, value)``, or None for one that is left out.
Option = str | tuple[str, Word] | None


#: Control, format (such as a change of the writing direction), surrogate, and line and
#: paragraph separators: a terminal acts on them, or shows nothing.
_UNSEEN = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_ESCAPES = {
    "\n": r"\n", "\t": r"\t", "\r": r"\r", "\\": r"\\",
    "'": r"\047", "!": r"\041",  # an older bash loses track of a quote, and expands the other
    "\0": r"\\0",  # no argument can hold it, and an escape for it would end the word there
}
_NOT_PLAIN = re.compile(r"[^A-Za-z0-9_ .:@/-]")


class Gap(str):
    """``<name>``: a visible gap for the reader to fill in.

    It is quoted only when needed, so only its plain characters are written. It keeps the
    others until then: a rule that looks for a secret has to see the name as it was given.
    """


class _HomePath(str):
    """A path whose leading ``~/`` the shell has to expand."""


class CommandLine(str):
    """One command line. It keeps its words, for a record that must redact each one first.

    Quoting splits a value at an apostrophe, and no redaction rule sees a secret that is
    in two pieces.
    """

    words: tuple[str, ...]


def gap(name: str, tail: str = "") -> Gap:
    """The visible gap ``<name>``, and *tail* after it, such as a file in a directory."""
    return Gap(f"<{name}>{tail}")


def _gap_parts(word: Gap) -> tuple[str, str]:
    name, _, tail = word[1:].rpartition(">")
    return name, tail


def or_gap(value: str | None, name: str) -> str:
    """*value*, or a visible gap while there is none."""
    return value if value and value.strip() else gap(name)


def _escaped(ch: str) -> str:
    """*ch* inside ``$'…'``, in octal, which every shell with such a quote reads alike."""
    if ch in _ESCAPES:
        return _ESCAPES[ch]
    if unicodedata.category(ch) not in _UNSEEN:
        return ch
    return "".join(f"\\{byte:03o}" for byte in ch.encode("utf-8", "surrogatepass"))


def quote(word: str) -> str:
    """*word* as one word of bash or zsh; of any POSIX shell without a control character."""
    if isinstance(word, Gap):
        name, tail = (_NOT_PLAIN.sub("_", part) for part in _gap_parts(word))
        return f"<{name}>{tail}"
    if isinstance(word, _HomePath):
        return f"~/{quote(word[2:])}"
    # Each distinct character once: a recorded word can be as long as a request body.
    chars = set(word)
    if any(unicodedata.category(ch) in _UNSEEN for ch in chars):
        return f"$'{word.translate({ord(ch): _escaped(ch) for ch in chars})}'"
    quoted = shlex.quote(word)
    # zsh replaces a bare `=name` with the path of `name`.
    return f"'{word}'" if quoted == word and word.startswith("=") else quoted


def join_words(words: Iterable[str]) -> CommandLine:
    """The command line of *words*, each quoted."""
    kept = tuple(words)
    shown = [quote(word) for word in kept]
    for i, word in enumerate(kept):
        if isinstance(word, Gap) and (i + 1 < len(kept) or not word.endswith(">")):
            shown[i] = f"'{shown[i]}'"
    line = CommandLine(" ".join(shown))
    line.words = kept
    return line


def changed_words(words: Iterable[str], change: Callable[[str], str]) -> list[str]:
    """*words* after *change*, where a gap stays a gap and an open ``~/`` stays open."""
    changed: list[str] = []
    for word in words:
        if isinstance(word, Gap):
            name, tail = _gap_parts(word)
            changed.append(gap(change(name), tail))
        elif isinstance(word, _HomePath):
            changed.append(_HomePath(f"~/{change(word[2:])}"))
        else:
            changed.append(change(word))
    return changed


def _word(value: Word) -> str:
    if isinstance(value, str):
        return value
    path = os.fspath(value)
    return _HomePath(path) if path.startswith("~/") and len(path) > 2 else path


def nova_argv(
    name: str, *args: Word, options: Sequence[Option] = (), options_first: bool = False
) -> list[str]:
    """The words of a command, not quoted yet, for a caller that has to change some first.

    *name* is the command as it is typed, such as ``nova kg ingest``.
    """
    arguments = [_word(arg) for arg in args]
    flags: list[str] = []
    for option in options:
        if isinstance(option, tuple):
            flags += [option[0], _word(option[1])]
        elif option is not None:
            flags.append(option)
    if any(len(arg) > 1 and arg.startswith("-") for arg in arguments):
        return [*name.split(), *flags, "--", *arguments]
    return [*name.split(), *(flags + arguments if options_first else arguments + flags)]


def nova_command(
    name: str, *args: Word, options: Sequence[Option] = (), options_first: bool = False
) -> CommandLine:
    """One ``nova`` command line to copy, with every value quoted."""
    return join_words(nova_argv(name, *args, options=options, options_first=options_first))
