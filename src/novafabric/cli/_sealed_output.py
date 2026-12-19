"""What a command may write into a sealed capsule: by default, nothing.

Commands write where the user says. When that is inside a sealed capsule, on a
file the seal covers, the write breaks the seal, so it is refused before the
command runs -- the rule the score writers follow. The rule is applied to the
whole command tree, by option name, so a new command with an output option has it
without asking.

A default output goes into the capsule the command reads. A sealed capsule takes
no such file: strict verification and the commands that sign refuse a file the
seal does not cover, so the command says to name a path outside it.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Any

import typer

from novafabric.capsule._manifest_write import (
    is_sealed,
    sealed_capsule_containing,
    sealed_capsule_protecting,
)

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


def warn_uncovered_output(values: list[Any]) -> None:
    """Say once, on stderr, that an output in a sealed capsule is not covered.

    A named output is the user's choice and is written. Nothing is said for
    ``-``, a URL, a number or a path outside every sealed capsule.
    """
    for value in values:
        for item in value if isinstance(value, (list, tuple)) else (value,):
            if not isinstance(item, (str, os.PathLike)) or str(item) in ("", "-"):
                continue
            if "://" in str(item):
                continue
            try:
                capsule = sealed_capsule_containing(Path(item).expanduser())
            except (OSError, ValueError):  # not a usable name: the command says so
                continue
            if capsule is not None:
                typer.echo(
                    f"warning: {item} is in the sealed capsule {capsule}; the seal does "
                    "not cover what is written there, so `nova verify` lists it as not "
                    "covered and `nova verify --strict` fails.",
                    err=True,
                )
                return


def sealed_default_refusal(
    capsule_dir: Path,
    name: str,
    *,
    instead: str = "Give --output a path outside the capsule.",
    label: str | None = None,
) -> str | None:
    """Why *name*, written by default, must not go into *capsule_dir*.

    ``None`` for an unsealed capsule. *label* names the capsule where its path
    must not be shown. The check reads nothing but the capsule's entries.
    """
    if not is_sealed(capsule_dir):
        return None
    return (
        f"capsule {label or capsule_dir} is sealed, so {name} is not written into it: "
        "`nova verify --strict` fails on a file the seal does not cover. "
        f"Nothing was written. {instead}"
    )


def refuse_default_in_sealed_capsule(capsule_dir: Path, name: str) -> None:
    """Refuse a command whose default output would go into a sealed capsule.

    Raises:
        typer.BadParameter: the capsule is sealed; the command must not run.
    """
    reason = sealed_default_refusal(capsule_dir, name)
    if reason is not None:
        raise typer.BadParameter(reason, param_hint="'--output'")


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
        warn_uncovered_output([kwargs.get(name) for name in outputs])
        return original(*args, **kwargs)

    setattr(guarded, GUARDED, True)
    command.callback = guarded


def guard_output_options(command: Any) -> None:
    """Guard the output options of *command* and of every command under it."""
    _guard_command(command)
    for child in getattr(command, "commands", {}).values():
        guard_output_options(child)
