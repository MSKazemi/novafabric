"""Refuse an unusable path option before a command reads or writes it.

An empty value is ``.`` to ``Path``, so ``--home "$UNSET"`` meant "here".
"""

from __future__ import annotations

import os
from pathlib import Path

import typer

from novafabric._paths import looks_like_url, registry_db_path

_NOT_A_URL = "must be a local path, not a URL (not shown: it may hold a password)"

_NOT_AN_ADDRESS = (
    "looks like a database address, not a local path (not shown: it may hold a "
    "password); start the name of a file with ./"
)


def non_empty_path(value: str | Path) -> Path:
    """Typer ``parser=`` for a path option whose empty value must not mean the cwd."""
    if not str(value).strip():
        raise typer.BadParameter("must not be empty")
    if looks_like_url(value):
        raise typer.BadParameter(_NOT_A_URL)
    return Path(value)


def bind_host_problem(host: str) -> str | None:
    """Why a server cannot bind *host*, or None.

    An empty host binds every interface. A name that cannot be encoded (not UTF-8, an
    empty or too long part) failed with a traceback once the listener was opened.
    """
    if not host.strip():
        return "the bind host is empty; name one, e.g. 127.0.0.1."
    try:
        host.encode("idna")
    except UnicodeError:
        return "the bind host is not a usable host name."
    return None


def require_utf8(value: str | None, what: str) -> None:
    """Exit 2 when *what* holds bytes that are not UTF-8. None and blank text pass."""
    try:
        (value or "").encode("utf-8")
    except UnicodeEncodeError:
        typer.echo(f"error: {what} is not valid UTF-8 text.", err=True)
        raise typer.Exit(code=2) from None


def require_text(value: str | None, what: str) -> None:
    """Exit 2 when *what* was given as blank text, or as bytes that are not UTF-8.

    None is an option that was left out, and passes.
    """
    require_utf8(value, what)
    if value is not None and not value.strip():
        typer.echo(f"error: {what} must not be empty.", err=True)
        raise typer.Exit(code=2)


def policy_db_to_write(value: str | Path) -> Path:
    """Typer ``parser=`` for a policy ``--db`` that is written.

    Refuses ``user:password@host`` with no scheme, as the Merkle log does. It
    reads the text as typed: ``Path`` drops the ``./`` that marks a file name.
    """
    from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
        MerkleLocationError,
        refuse_address_without_scheme,
    )

    path = non_empty_path(value)
    try:
        refuse_address_without_scheme(value)
    except MerkleLocationError:
        # Its text advises a postgresql:// URL, which this option refuses.
        raise typer.BadParameter(_NOT_AN_ADDRESS) from None
    return path


def policy_db_to_read(value: str | Path) -> Path:
    """As :func:`policy_db_to_write`, but an existing file of that name is read."""
    return non_empty_path(value) if Path(value).is_file() else policy_db_to_write(value)


def require_choice(value: str, option: str, choices: tuple[str, ...]) -> None:
    """Exit 2 when *option* holds none of *choices*: it was taken for the default."""
    if value not in choices:
        listed = ", ".join(choices)
        typer.echo(f"error: {option} must be one of {listed}, got {value!r}.", err=True)
        raise typer.Exit(code=2)


def require_local_path(path: str | Path | None, what: str) -> None:
    """Exit 2 when a URL was given as *what*. Taken for a path it would be created,
    or printed, as a directory named after it, password included."""
    if path is not None and looks_like_url(path):
        typer.echo(f"error: {what} {_NOT_A_URL}.", err=True)
        raise typer.Exit(code=2)


def sqlite_file_problem(path: Path, what: str = "registry database") -> str | None:
    """Why *path* cannot be the *what*, or None.

    A missing or empty file is no problem: SQLite creates the database there.
    """
    if looks_like_url(path):
        return f"the {what} {_NOT_A_URL}."
    try:
        with path.open("rb") as handle:
            header = handle.read(16)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"the {what} {path} cannot be read ({exc.strerror})."
    except ValueError:  # a config file can hold one; an argument cannot
        return f"the {what} path holds a NUL byte."
    if header and header != b"SQLite format 3\x00":
        return f"the {what} {path} is not a SQLite database."
    return None


def require_sqlite_database(
    path: Path | None, *, named_by: str | None = None, what: str = "registry database"
) -> None:
    """Exit 2 when *path* (default: the registry) is something SQLite cannot open.

    With *named_by* (what gave *path*), a missing file is refused too:
    the command only reads it, and creating it would answer for a mistyped path.
    """
    require_local_path(path, f"the {what}")
    if named_by is not None and path is not None and not path.exists():
        typer.echo(f"error: {named_by} does not exist: {path}", err=True)
        raise typer.Exit(code=2)
    problem = sqlite_file_problem(path or registry_db_path(), what)
    if problem is not None:
        typer.echo(f"error: {problem}", err=True)
        raise typer.Exit(code=2)


def require_directory(path: Path | None, option: str, *, must_exist: bool = False) -> None:
    """Exit 2 when the *option* value is not a directory.

    Without *must_exist* a missing path passes: the command may create it.
    """
    require_local_path(path, option)
    if path is None or path.is_dir() or (not must_exist and not path.exists()):
        return
    typer.echo(f"error: {option} is not a directory: {path}", err=True)
    raise typer.Exit(code=2)


def unlistable_directory_problem(path: Path) -> str | None:
    """Why the entries of the directory *path* cannot be listed, or None.

    A missing path is no problem. A file, or a directory without permission, was
    read as a capsule store with nothing in it.
    """
    try:
        with os.scandir(path):
            pass
    except FileNotFoundError:
        return None
    except OSError as exc:
        return exc.strerror or type(exc).__name__
    return None if os.access(path, os.X_OK) else "Permission denied"


def output_directory_problem(path: Path) -> str | None:
    """Why *path* cannot be, or become, a directory that is written to, or None."""
    try:
        path.stat()
    except FileNotFoundError:
        if path.is_symlink():
            return "it is a link to nothing"
        # path.parent of "." is "." again, but "." exists.
        return output_directory_problem(path.parent)
    except OSError as exc:
        return exc.strerror or type(exc).__name__
    if not path.is_dir():
        return f"not a directory: {path}"
    return None if os.access(path, os.W_OK | os.X_OK) else f"Permission denied: {path}"


def output_file_problem(path: Path, *, creates_parents: bool = False) -> str | None:
    """Why the file *path* cannot be created or written, or None. Writes nothing."""
    try:
        path.stat()
    except FileNotFoundError:
        # A dangling link is written through, so its target's directory is what counts.
        parent = Path(os.path.realpath(path)).parent
        if not creates_parents and not parent.is_dir():
            return f"its directory does not exist: {parent}"
        return output_directory_problem(parent)
    except OSError as exc:
        return exc.strerror or type(exc).__name__
    if path.is_dir():
        return "it is a directory"
    return None if os.access(path, os.W_OK) else "Permission denied"


def require_writable_file(
    path: Path | None,
    option: str,
    *,
    source: Path | None = None,
    creates_parents: bool = False,
) -> None:
    """Exit 2 when the *option* file cannot be written, or is *source*, the input.

    For an output written last: without this the command did all its work, then
    failed on the file that says what it did.
    """
    require_local_path(path, option)
    if path is None:
        return
    problem = output_file_problem(path, creates_parents=creates_parents)
    if problem is None and source is not None and path.exists() and path.samefile(source):
        problem = "it is the file being read"
    if problem is not None:
        typer.echo(f"error: {option} cannot be written: {path} ({problem}).", err=True)
        raise typer.Exit(code=2)


def require_writable_directory(path: Path, option: str) -> None:
    """Exit 2 when *path* is not a directory that can be written, or created."""
    require_local_path(path, option)
    if (problem := output_directory_problem(path)) is not None:
        typer.echo(f"error: {option} cannot be written: {path} ({problem}).", err=True)
        raise typer.Exit(code=2)
