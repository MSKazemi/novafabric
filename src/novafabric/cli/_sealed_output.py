"""No command writes its output over a file a capsule's seal covers.

Commands write where the user says. When that is inside a sealed capsule, on a
file the seal covers, the write breaks the seal, so it is refused before the
command runs -- the rule the score writers follow. The rule is applied to the
whole command tree, by option name, so a new command with an output option has it
without asking.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Any

import typer

from novafabric.capsule._manifest_write import sealed_capsule_protecting

#: Option names that name what a command writes.
OUTPUT_FLAGS: frozenset[str] = frozenset(
    {
        "--output", "-o", "--out", "--report", "--slsa-out", "--public-key-out", "--html",
        "--json", "--target-db",
    }
)

#: Set on a callback that checks its output options.
GUARDED = "__novafabric_output_guard__"


def refuse_sealed_output(value: Any, *, flag: str = "--output") -> None:
    """Refuse *value* when writing it would change what a capsule's seal covers.

    *value* is what an output option was given: a path, a list of paths, or
    nothing to check (``None``, a number, ``-`` for stdout). Only an existing file
    is looked at, through any link, as a plain write would follow it; the check
    reads the seal and writes nothing.

    Raises:
        typer.BadParameter: the seal covers the file; the command must not run.
    """
    if isinstance(value, (list, tuple)):
        for item in value:
            refuse_sealed_output(item, flag=flag)
        return
    if not isinstance(value, (str, os.PathLike)) or str(value) in ("", "-"):
        return
    try:
        path = Path(os.path.realpath(Path(value).expanduser()))
        if not path.is_file():
            return
    except (OSError, ValueError):  # not a usable name: the command says so
        return
    capsule = sealed_capsule_protecting(path)
    if capsule is not None:
        raise typer.BadParameter(
            f"capsule {capsule} is sealed and the seal covers {path.name}; writing it "
            "would break the seal. Nothing was written. Write the output outside the "
            "capsule.",
            param_hint=f"'{flag}'",
        )


def _guard_command(command: Any) -> None:
    outputs = {
        param.name: max(param.opts, key=len)
        for param in command.params
        if not getattr(param, "is_flag", False) and OUTPUT_FLAGS.intersection(param.opts)
    }
    original = command.callback
    if not outputs or original is None or getattr(original, GUARDED, False):
        return

    @functools.wraps(original)
    def guarded(*args: Any, **kwargs: Any) -> Any:
        for name, flag in outputs.items():
            refuse_sealed_output(kwargs.get(name), flag=flag)
        return original(*args, **kwargs)

    setattr(guarded, GUARDED, True)
    command.callback = guarded


def guard_output_options(command: Any) -> None:
    """Guard the output options of *command* and of every command under it."""
    _guard_command(command)
    for child in getattr(command, "commands", {}).values():
        guard_output_options(child)
