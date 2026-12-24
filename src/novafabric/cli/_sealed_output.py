"""What a command may write into a sealed or a held capsule.

Into a sealed one, by default, nothing.

Commands write where the user says. When that is inside a sealed capsule, on a
file the seal covers, the write breaks the seal, so it is refused before the
command runs -- the rule the score writers follow. The rule is applied to the
whole command tree, by option name, so a new command with an output option has it
without asking. Database file options are refused the same way, and a directory a
command names its own files in may not be anywhere in a sealed capsule.

A default output goes into the capsule the command reads. A sealed capsule takes
no such file: strict verification and the commands that sign refuse a file the
seal does not cover, so the command says to name a path outside it.

A legal hold or WORM lock keeps the files that are there. An output, default or
named, may be added to a held capsule, and may not replace a file in it.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Any

import typer

from novafabric.capsule._held import capsule_naming, replace_blocked, stores_as_spelled
from novafabric.capsule._manifest_write import (
    is_sealed,
    sealed_capsule_containing,
    sealed_capsule_protecting,
    uncovered_reported,
)

#: Option names that name what a command writes.
OUTPUT_FLAGS: frozenset[str] = frozenset(
    {
        "--output", "-o", "--out", "--report", "--slsa-out", "--public-key-out", "--html",
        "--json", "--target-db",
    }
)

#: Database and store files a command opens for writing. Guarded like an output.
STORE_FLAGS: frozenset[str] = frozenset(
    {
        "--db", "--db-path", "--alias-db", "--queue-db", "--path", "--cost-db", "--lineage-db",
        "--wal-db", "--worm-db", "--merkle-db", "--key-path",
    }
)

#: Directories a command names its own files in. None may be in a sealed capsule.
DIRECTORY_FLAGS: frozenset[str] = frozenset(
    {
        "--dest", "--output-dir", "--session-dir", "--home", "--outputs", "--kuzu-path",
        "--views-dir", "--experiments-dir", "--runs-dir",
    }
)

#: (command, flag) that write a file under an option name that elsewhere is read.
COMMAND_FILES: frozenset[tuple[str, str]] = frozenset(
    {("server scim-map-group", "--config"), ("migrate-to-postgres", "--log")}
)

#: (command, flag) that name files of their own in a directory they are given,
#: under an option name that elsewhere is read.
COMMAND_DIRECTORIES: frozenset[tuple[str, str]] = frozenset(
    {
        ("collector rebuild", "--target"),
        ("diagnose", "--replay-dir"),
        ("import", "--capsule-dir"),
    }
)

#: (command, flag) that only read the directory they name.
READ_DIRECTORIES: frozenset[tuple[str, str]] = frozenset(
    {("verify", "--dest"), ("verify", "--home")}
)

#: Set on a callback that checks its output options.
GUARDED = "__novafabric_output_guard__"


def sealed_output_reason(value: str | os.PathLike[str]) -> str | None:
    """Why *value*, an existing file, must not be written, or None.

    Looked at through any link, as a plain write would follow it. The check reads
    the seal and writes nothing.
    """
    try:
        path = Path(os.path.realpath(Path(value).expanduser()))
        if not path.is_file():
            return None
    except (OSError, ValueError):  # not a usable name: the command says so
        return None
    capsule = sealed_capsule_protecting(path)
    if capsule is None:
        return None
    return (
        f"capsule {capsule} is sealed and the seal covers {path.name}; writing it "
        "would break the seal. Nothing was written. Use a path outside the capsule."
    )


def held_output_reason(
    path: Path,
    *,
    capsule: Path | None = None,
    stores: tuple[Path, ...] = (),
    instead: str = "Give --output a path outside the capsule.",
) -> str | None:
    """Why the file at *path* must stay as it is under a hold or WORM lock, or None.

    *capsule* and *stores* are as in :func:`~novafabric.capsule._held.replace_blocked`.
    """
    blocked = replace_blocked(path, capsule=capsule, stores=stores)
    if blocked is None:
        return None
    return f"{blocked} {path.name} is already in the capsule. Nothing was written. {instead}"


def _refuse_held_output(value: Any, *, flag: str) -> None:
    """Refuse an existing file of a held capsule, looked at through any link."""
    for path in _values(value):
        try:
            spelled = Path(path).expanduser()
            real = Path(os.path.realpath(spelled))
            if not real.is_file():
                continue
        except (OSError, ValueError):  # not a usable name: the command says so
            continue
        # As spelled too: holds beside a linked store are found from the link.
        reason = held_output_reason(
            real,
            stores=stores_as_spelled(spelled),
            instead=f"Give {flag} a path outside the capsule.",
        )
        if reason is not None:
            raise typer.BadParameter(reason, param_hint=f"'{flag}'")


def sealed_directory_reason(value: str | os.PathLike[str]) -> str | None:
    """Why nothing may be written into the directory *value*, or None.

    The command chooses the names it writes there, so one of them can be a file
    the seal covers. A URL other than ``file://`` is not a directory here.
    """
    text = os.fspath(value)
    if "://" in text:
        return None
    try:
        path = Path(os.path.realpath(Path(text).expanduser()))
        capsule = None if path.is_file() else sealed_capsule_containing(path)
    except (OSError, ValueError):
        return None
    if capsule is None:
        return None
    return (
        f"{path} is in the sealed capsule {capsule}, where the files this command "
        "names can replace sealed ones. Nothing was written. Use a directory outside "
        "the capsule."
    )


def _values(value: Any) -> list[str | os.PathLike[str]]:
    """The paths in what an option was given: none for ``None``, a number or ``-``."""
    if isinstance(value, (list, tuple)):
        return [path for item in value for path in _values(item)]
    if not isinstance(value, (str, os.PathLike)) or str(value) in ("", "-"):
        return []
    return [value]


def refuse_sealed_output(value: Any, *, flag: str = "--output") -> None:
    """Refuse *value* when writing it would change what a capsule's seal covers.

    *value* is what a file option was given: a path, a list of paths, or nothing
    to check. Only an existing file is looked at.

    Raises:
        typer.BadParameter: the seal covers the file; the command must not run.
    """
    for path in _values(value):
        reason = sealed_output_reason(path)
        if reason is not None:
            raise typer.BadParameter(reason, param_hint=f"'{flag}'")


def _refuse_sealed_directory(value: Any, *, flag: str, existing_only: bool) -> None:
    for path in _values(value):
        if existing_only and not os.path.isdir(os.path.expanduser(path)):
            continue
        reason = sealed_directory_reason(path)
        if reason is not None:
            raise typer.BadParameter(reason, param_hint=f"'{flag}'")


def warn_uncovered_output(values: list[Any]) -> bool:
    """Say once, on stderr, that an output in a sealed capsule is not covered.

    Returns True when it was said.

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
                return True
    return False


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


def refuse_default_output(capsule_dir: Path, name: str) -> None:
    """Refuse a default output into a sealed capsule, or over a file of a held one.

    Raises:
        typer.BadParameter: the command must not run.
    """
    reason = sealed_default_refusal(capsule_dir, name) or held_output_reason(
        capsule_dir / name, capsule=capsule_dir
    )
    if reason is not None:
        raise typer.BadParameter(reason, param_hint="'--output'")


def refuse_chosen_output(path: Path, *, flag: str = "--output") -> None:
    """Refuse a file the command named itself where the same file given as *flag* would be.

    Raises:
        typer.BadParameter: the seal covers the file, or a hold keeps it; nothing may
            be written.
    """
    refuse_sealed_output(path, flag=flag)
    _refuse_held_output(path, flag=flag)


def refuse_renamed_output(path: Path, *, flag: str = "--output") -> None:
    """As :func:`refuse_chosen_output`, for a file the command replaces by a rename.

    A rename takes a link at *path* away, so a held capsule keeps that link too,
    wherever it leads.

    Raises:
        typer.BadParameter: the seal covers the file, or a hold keeps it; nothing may
            be written.
    """
    refuse_chosen_output(path, flag=flag)
    capsule = capsule_naming(path) if path.is_symlink() else None
    if capsule is None:
        return
    reason = held_output_reason(
        path,
        capsule=capsule,
        stores=stores_as_spelled(path),
        instead=f"Give {flag} a path outside the capsule.",
    )
    if reason is not None:
        raise typer.BadParameter(reason, param_hint=f"'{flag}'")


def check_chosen_output(path: Path, *, flag: str = "--output") -> None:
    """Check a file the command named itself, as a named output is checked.

    For a default in the working directory, which can lie in a sealed capsule.

    Raises:
        typer.BadParameter: the seal covers the file, or a hold keeps it; nothing may
            be written.
    """
    refuse_chosen_output(path, flag=flag)
    warn_uncovered_output([path])


def refuse_chosen_directory(path: Path, *, flag: str = "--output-dir") -> None:
    """Refuse a default directory where the same directory given as *flag* would be.

    Raises:
        typer.BadParameter: the directory is in a sealed capsule.
    """
    _refuse_sealed_directory(path, flag=flag, existing_only=False)


def _guard_command(command: Any, path: str) -> None:
    flags = OUTPUT_FLAGS | STORE_FLAGS | DIRECTORY_FLAGS
    outputs = {
        param.name: max(param.opts, key=len)
        for param in command.params
        if not getattr(param, "is_flag", False)
        and (
            flags.intersection(param.opts)
            or any((path, o) in COMMAND_FILES | COMMAND_DIRECTORIES for o in param.opts)
        )
    }
    directories = {
        name
        for name, flag in outputs.items()
        if flag in DIRECTORY_FLAGS or (path, flag) in COMMAND_DIRECTORIES
    }
    original = command.callback
    if not outputs or original is None or getattr(original, GUARDED, False):
        return

    @functools.wraps(original)
    def guarded(*args: Any, **kwargs: Any) -> Any:
        for name, flag in outputs.items():
            value = kwargs.get(name)
            if name in directories:
                if (path, flag) not in READ_DIRECTORIES:
                    _refuse_sealed_directory(value, flag=flag, existing_only=False)
                continue
            refuse_sealed_output(value, flag=flag)
            if flag in OUTPUT_FLAGS:  # an output may name a directory
                _refuse_held_output(value, flag=flag)
                _refuse_sealed_directory(value, flag=flag, existing_only=True)
        said = warn_uncovered_output(
            [kwargs.get(name) for name in outputs if name not in directories]
        )
        # A library writer under this command does not say it a second time.
        token = uncovered_reported.set(said or uncovered_reported.get())
        try:
            return original(*args, **kwargs)
        finally:
            uncovered_reported.reset(token)

    setattr(guarded, GUARDED, True)
    command.callback = guarded


def guard_output_options(command: Any, path: str = "") -> None:
    """Guard the write options of *command* and of every command under it."""
    _guard_command(command, path)
    for name, child in getattr(command, "commands", {}).items():
        guard_output_options(child, f"{path} {name}".strip())
