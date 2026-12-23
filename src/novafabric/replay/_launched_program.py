"""Is the program a replay launches a Python interpreter the replay can observe?

A mocked replay observes a process through the ``sitecustomize`` it puts on
``PYTHONPATH``. Events from *some* Python process do not show that the launched one
was observed: a shell's Python child reports in while the shell, and whatever else it
ran, does not. So the verdict needs the launched program itself to be a Python
interpreter (or a script whose ``#!`` line names one) that was not started with a
flag that skips the hooks (``-I``, ``-E``, ``-S``); the observers' own events then
show that it reported in.

The rule is deliberately narrow: a wrapper that only ``exec``\\ s Python (``env``,
``uv run``, a version manager's shell shim) is not recognised, because what such a
wrapper did before it was not observed. The one exception is the exact ``sh``
trampoline that pip and uv write as a console script, which does nothing else.
Reads at most the first bytes of the file it resolves; runs nothing.

The command comes from a capsule. Where the replayed command may read only part of
the host (a server's sandbox), ``readable`` names that part and no file outside it
is looked into, so the answer says nothing about one.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

#: ``python``, ``python3``, ``python3.12``, ``python3.13t``, ``pypy3`` (+ ``.exe``).
_PYTHON_NAME = re.compile(r"(?:python|pypy)(?:\d+(?:\.\d+)*)?[dt]?(?:\.exe)?", re.IGNORECASE)
#: Native executable magic numbers: ELF, Mach-O (both byte orders, fat), PE.
_BINARY_MAGIC = (
    b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"MZ",
)
#: Flags under which the interpreter does not load the replay's ``sitecustomize``.
_UNOBSERVED_FLAGS = frozenset("IES")
#: Short options whose value is the rest of the word, or else the next word.
_VALUE_FLAGS = frozenset("WX")
#: Enough for the ``sh`` trampoline, which exists because the path is long.
_HEADER_BYTES = 8192
#: The second line of the ``sh`` trampoline pip and uv write for a console script
#: whose interpreter path does not fit on a ``#!`` line: ``sh`` does nothing but
#: ``exec`` the named literal path, and Python reads the line as part of a string.
_TRAMPOLINE_EXEC = re.compile(
    "'''exec' "
    r"""(?:"(?P<double>/[^"$`\\]+)"|'(?P<single>/[^']+)'|"""
    r"""(?P<bare>/[^\s"'$`\\;&|()<>]+))"""
    r' "\$0" "\$@"'
)


@dataclass(frozen=True)
class LaunchedProgram:
    """What the replay launches: ``problem`` is ``None`` for an observable Python."""

    problem: str | None


def _within(path: str, roots: Sequence[Path]) -> str | None:
    """*path* resolved, if it is inside *roots* both as named and as resolved. A
    name outside them is not looked up at all."""
    resolved = os.path.abspath(path)
    for again in (False, True):
        if again:
            resolved = os.path.realpath(resolved)
        if not any(
            resolved == root or resolved.startswith(root.rstrip(os.sep) + os.sep)
            for r in roots
            for root in (os.path.abspath(r), os.path.realpath(r))
        ):
            return None
    return resolved


def _is_python_binary(path: str, readable: Sequence[Path] | None) -> bool:
    if readable is not None:
        inside = _within(path, readable)
        if inside is None:
            return False
        path = inside
    real = os.path.realpath(path)
    if not _PYTHON_NAME.fullmatch(os.path.basename(real)):
        return False
    return _header(real, readable).startswith(_BINARY_MAGIC)


def _header(path: str, readable: Sequence[Path] | None) -> bytes:
    if readable is not None:
        inside = _within(path, readable)
        if inside is None:
            return b""
        path = inside
    try:
        if not os.path.isfile(path):
            return b""
        with open(path, "rb") as handle:
            return handle.read(_HEADER_BYTES)
    except OSError:
        return b""


def _unobserved_flag(options: Sequence[str]) -> str | None:
    """The first ``-I`` / ``-E`` / ``-S`` among the interpreter's own options."""
    skip = False
    for word in options:
        if skip:
            skip = False
            continue
        if word == "--check-hash-based-pycs":
            skip = True
            continue
        if not word.startswith("-") or word in ("-", "--"):
            return None  # the script (or stdin): what follows is the program's own
        if word.startswith("--"):
            continue
        for index, letter in enumerate(word[1:], start=1):
            if letter in "cm":
                return None  # the rest belongs to the code or module run
            if letter in _UNOBSERVED_FLAGS:
                return f"-{letter}"
            if letter in _VALUE_FLAGS:
                skip = index == len(word) - 1
                break
    return None


def _shebang(header: bytes) -> list[str]:
    line = header[2:].split(b"\n", 1)[0]
    return line.decode("utf-8", "replace").split()


def _trampoline_interpreter(header: bytes) -> str | None:
    """The interpreter an exact ``sh`` trampoline execs, else ``None``."""
    lines = header.decode("utf-8", "replace").split("\n")
    if len(lines) < 4 or lines[0] != "#!/bin/sh" or lines[2] != "' '''":
        return None
    match = _TRAMPOLINE_EXEC.fullmatch(lines[1])
    if match is None:
        return None
    return match["double"] or match["single"] or match["bare"]


def launched_program_problem(
    command: Sequence[str],
    *,
    cwd: Path,
    path: str | None,
    readable: Sequence[Path] | None = None,
) -> str | None:
    """``None`` when *command* starts an observable Python interpreter, else why not.

    *cwd* and *path* are the working directory and ``PATH`` the replay launches it
    with; *readable*, when set, is all of the host that may be looked into. The
    answer names no argument of the command (one may carry a secret).
    """
    if not command:
        return "there is no command"
    program = str(command[0])
    name = os.path.basename(program) or "?"
    if os.sep in program:
        resolved: str | None = os.path.join(cwd, program)
    else:
        resolved = shutil.which(program, path=path)
    header = _header(resolved, readable) if resolved else b""
    if resolved is None or not header:
        return f"the launched program {name!r} could not be read"
    options = list(command[1:])
    trampoline = _trampoline_interpreter(header)
    if trampoline is not None and _is_python_binary(trampoline, readable):
        flag = None
    elif header.startswith(b"#!"):
        words = _shebang(header)
        if words and os.path.basename(words[0]) == "env":
            # Skip env's own options and assignments only: what follows the
            # program name is the interpreter's.
            words = words[1:]
            while words and (words[0].startswith("-") or "=" in words[0]):
                words = words[1:]
            interpreter = shutil.which(words[0], path=path) if words else None
        else:
            interpreter = words[0] if words else None
        if interpreter is None or not _is_python_binary(interpreter, readable):
            return f"the launched program {name!r} is a script that does not name Python"
        flag = _unobserved_flag([*words[1:], "-"])
    else:
        if not _is_python_binary(resolved, readable):
            return f"the launched program {name!r} is not a Python interpreter"
        flag = _unobserved_flag(options)
    if flag is not None:
        return f"Python was started with {flag}, which skips the replay's observers"
    return None
