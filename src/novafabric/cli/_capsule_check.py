"""Refuse an empty or damaged capsule before a command reports on it.

A report or export over a directory that holds nothing, or whose manifest cannot
be read, looks like a finished result: "0 media parts", "no operations on this
key", a RO-Crate with no run in it. This is the one check the commands that
write or print such a report share.

It judges only what no other check owns, so existing refusals keep their wording
and exit codes: a path that is not a directory, a manifest that is a link or a
special file, and a sealed capsule (the seal check decides about that one) are
all left to the command. The exception is a ``.seal`` that cannot be read: a command
that does not verify the seal itself would read past it, so it is refused here.
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Sequence
from pathlib import Path

import typer

from novafabric._capsule_incomplete import holds_unredacted_streams, unredacted_capsule_message
from novafabric._capsule_manifest import (
    MANIFEST_NAMES,
    SEALED_ENVELOPE,
    CapsuleManifestError,
    read_capsule_manifest,
)

__all__ = ["capsule_problem", "require_readable_capsule"]


def require_readable_capsule(
    capsule_dir: Path,
    command: str,
    *,
    code: int = 1,
    records: Sequence[str] = (),
    manifest_optional: bool = False,
    seal_checked: bool = False,
) -> None:
    """Exit with *code* and one ``error:`` line when *capsule_dir* cannot be reported on.

    A manifest that is present must be a readable mapping. Without a manifest the
    directory is refused, unless it holds one of *records* (the files *command*
    reads) or *manifest_optional* is set (*command* has its own answer for that).
    A ``.seal`` that cannot be read hides the signed manifest, so the directory is
    refused, unless *seal_checked* is set (*command* verifies the seal itself).
    """
    problem = capsule_problem(
        capsule_dir,
        command,
        records=records,
        manifest_optional=manifest_optional,
        seal_checked=seal_checked,
    )
    if problem is None:
        return
    typer.echo(f"error: {problem}", err=True)
    raise typer.Exit(code=code)


def capsule_problem(
    capsule_dir: Path,
    command: str,
    *,
    records: Sequence[str] = (),
    manifest_optional: bool = False,
    seal_checked: bool = False,
) -> str | None:
    """Why :func:`require_readable_capsule` would refuse *capsule_dir*, or None."""
    if not capsule_dir.is_dir() or os.path.lexists(capsule_dir / SEALED_ENVELOPE):
        return None
    present = [n for n in MANIFEST_NAMES if os.path.lexists(capsule_dir / n)]
    if not present:
        if manifest_optional or any(os.path.lexists(capsule_dir / n) for n in records):
            return None
        if holds_unredacted_streams(capsule_dir):
            return unredacted_capsule_message(command, capsule_dir)
        return f"not a capsule directory (no capsule.yaml): {capsule_dir}"
    path = capsule_dir / present[0]
    if path.is_symlink() or not path.is_file():
        return None
    try:
        read_capsule_manifest(capsule_dir, operation=command)
    except CapsuleManifestError as exc:
        if exc.rel == SEALED_ENVELOPE:
            if seal_checked:
                return None
            shown = shlex.quote(str(capsule_dir))
            return f"the capsule's seal cannot be read; run `nova verify {shown}` for the reasons"
        return f"damaged capsule: {exc.rel} is not a readable manifest: {capsule_dir}"
    return None
