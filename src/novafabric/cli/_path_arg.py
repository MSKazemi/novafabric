"""Refuse an unusable path option before a command reads or writes it.

An empty value is ``.`` to ``Path``, so ``--home "$UNSET"`` meant "here".
"""

from __future__ import annotations

from pathlib import Path

import typer

from novafabric._paths import registry_db_path


def non_empty_path(value: str | Path) -> Path:
    """Typer ``parser=`` for a path option whose empty value must not mean the cwd."""
    if not str(value).strip():
        raise typer.BadParameter("must not be empty")
    return Path(value)


def sqlite_file_problem(path: Path) -> str | None:
    """Why *path* cannot be the registry database, or None.

    A missing or empty file is no problem: SQLite creates the database there.
    """
    try:
        with path.open("rb") as handle:
            header = handle.read(16)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"the registry database {path} cannot be read ({exc.strerror})."
    if header and header != b"SQLite format 3\x00":
        return f"the registry database {path} is not a SQLite database."
    return None


def require_sqlite_database(path: Path | None) -> None:
    """Exit 2 when *path* (default: the registry) is something SQLite cannot open."""
    problem = sqlite_file_problem(path or registry_db_path())
    if problem is not None:
        typer.echo(f"error: {problem}", err=True)
        raise typer.Exit(code=2)


def require_directory(path: Path | None, option: str, *, must_exist: bool = False) -> None:
    """Exit 2 when the *option* value is not a directory.

    Without *must_exist* a missing path passes: the command may create it.
    """
    if path is None or path.is_dir() or (not must_exist and not path.exists()):
        return
    typer.echo(f"error: {option} is not a directory: {path}", err=True)
    raise typer.Exit(code=2)
