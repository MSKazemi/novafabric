"""Refuse an empty or damaged capsule before a command reports on it.

A report or export over a directory that holds nothing, or whose manifest cannot
be read, looks like a finished result: "0 media parts", "no operations on this
key", a RO-Crate with no run in it. This is the one check the commands that
write or print such a report share.

It judges only what no other check owns, so existing refusals keep their wording
and exit codes: a path that is not a directory, a manifest that is a link or a
special file, and a sealed capsule (the seal check decides about that one) are
all left to the command. The exception is a command that does not verify the seal
itself and would read past a broken one: a signed manifest that cannot be read is
refused here, and any other seal that does not verify is said on stderr.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from novafabric._capsule_incomplete import holds_unredacted_streams, unredacted_capsule_message
from novafabric._capsule_manifest import (
    MANIFEST_NAMES,
    SEALED_ENVELOPE,
    CapsuleManifestError,
    read_capsule_manifest,
)
from novafabric._command_line import nova_command
from novafabric._oneline import visible
from novafabric._skipped_lines import count_skipped_lines, skipped_lines_notes

if TYPE_CHECKING:
    from novafabric.trust.novaseal.removed_seal import ConfiguredLog

__all__ = [
    "capsule_problem",
    "echo_components_left_out",
    "echo_skipped_lines",
    "require_readable_capsule",
    "require_readable_seal",
    "say_broken_seal",
    "say_seal_finding",
    "unusable_seal_problem",
    "warn_skipped_lines",
]


def require_readable_capsule(
    capsule_dir: Path,
    command: str,
    *,
    code: int = 1,
    records: Sequence[str] = (),
    manifest_optional: bool = False,
    seal_checked: bool = False,
    deciding: bool = False,
) -> bool:
    """Exit with *code* and one ``error:`` line when *capsule_dir* cannot be reported on.

    A manifest that is present must be a readable mapping. Without a manifest the
    directory is refused, unless it holds one of *records* (the files *command*
    reads) or *manifest_optional* is set (*command* has its own answer for that).
    A ``.seal`` that cannot be read hides the signed manifest, so the directory is
    refused, unless *seal_checked* is set (*command* verifies the seal itself).

    Returns False when the seal does not verify or could not be checked
    (:func:`say_broken_seal`), for a command whose exit code is a verdict. Always True
    with *seal_checked*. Such a command sets *deciding*.
    """
    problem = capsule_problem(
        capsule_dir,
        command,
        records=records,
        manifest_optional=manifest_optional,
        seal_checked=seal_checked,
    )
    if problem is None:
        return seal_checked or not say_broken_seal(capsule_dir, deciding=deciding)
    typer.echo(f"error: {problem}", err=True)
    raise typer.Exit(code=code)


def unusable_seal_problem(capsule_dir: Path) -> str | None:
    """Why a command that does not verify the seal refuses *capsule_dir*'s ``.seal``, or None.

    A file or a link there, a directory that may not be looked into, or a signed manifest
    that cannot be read is not "not sealed".
    """
    if not os.path.lexists(capsule_dir / ".seal"):
        return None
    try:
        read_capsule_manifest(capsule_dir, operation="this command")
    except CapsuleManifestError as exc:
        if exc.rel == SEALED_ENVELOPE:
            command = nova_command("nova verify", capsule_dir)
            return f"the capsule's seal cannot be read; run `{command}` for the reasons"
    return None


def require_readable_seal(capsule_dir: Path, *, code: int, deciding: bool = False) -> bool:
    """The seal half of :func:`require_readable_capsule`, which has the same return value.

    For a command with an answer of its own for a missing or damaged manifest.
    """
    problem = unusable_seal_problem(capsule_dir)
    if problem is not None:
        typer.echo(f"error: {problem}", err=True)
        raise typer.Exit(code=code)
    return not say_broken_seal(capsule_dir, deciding=deciding)


def say_broken_seal(
    capsule_dir: Path, *, run_log: ConfiguredLog | None = None, deciding: bool = False
) -> bool:
    """Say on stderr that the seal does not verify or could not be checked; True if so.

    Never on stdout, which can be the report, and never an exit: that is the command's.
    This reads every sealed file. *run_log* is one read of the NovaSeal log for a command
    that checks many capsules.

    While the NovaSeal configuration cannot be used, a capsule without a seal may be one whose
    seal was removed. A command whose exit code is a verdict sets *deciding*: that is a finding
    too. For a report it is a note.
    """
    from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
        note_removed_seal_not_checked,
        seal_verdict,
        seal_verdict_for_reading,
    )

    if not capsule_dir.is_dir():
        return False
    if deciding:
        verdict = seal_verdict(capsule_dir)
    else:
        verdict = seal_verdict_for_reading(capsule_dir, run_log=run_log)
        if verdict.coverage == "absent":
            note_removed_seal_not_checked(capsule_dir, run_log)
    if verdict.coverage != "invalid":
        return False
    say_seal_finding(
        capsule_dir, verdict.reason, verdict.detail if verdict.reason == "seal_removed" else ""
    )
    return True


#: The reasons that say the check did not finish, not what it found.
_NOT_CHECKED = ("verification_error", "seal_config_unusable")


def say_seal_finding(
    capsule_dir: Path, reason: str | None, detail: str = "", *, files_differ: bool = False
) -> None:
    """The one wording of :func:`say_broken_seal`; *detail* replaces it for a removed seal.

    A check that did not finish (:data:`_NOT_CHECKED`) says nothing about the capsule, so it
    is not blamed, unless the caller compared the files itself (*files_differ*).
    """
    name = visible(capsule_dir.resolve().name)
    meaning = "What this command reads from the capsule may have been changed."
    if detail:
        found = f"{name}: {visible(detail)}"
    elif reason in _NOT_CHECKED:
        if os.path.lexists(capsule_dir / ".seal"):
            found = f"the seal of {name} could not be checked{_why_not_checked(reason)}."
        else:
            found = (
                f"{name} has no seal, and it could not be checked whether one was "
                f"removed{_why_not_checked(reason)}."
            )
        if files_differ:
            found += " Files differ from the digests it lists."
        else:
            meaning = "Whether the capsule was changed is not known."
    else:
        found = f"the seal of {name} does not verify (reason: {reason})."
    typer.echo(
        f"Finding: {found} {meaning} Run "
        f"`{nova_command('nova verify', capsule_dir)}` for the reasons.",
        err=True,
    )


def _why_not_checked(reason: str) -> str:
    from novafabric.trust.novaseal.config import seal_config_problem  # noqa: PLC0415

    problem = seal_config_problem()
    if problem is None:
        return f" (reason: {reason})"
    return f": the NovaSeal configuration of this host cannot be used: {visible(problem)}"


def capsule_problem(
    capsule_dir: Path,
    command: str,
    *,
    records: Sequence[str] = (),
    manifest_optional: bool = False,
    seal_checked: bool = False,
) -> str | None:
    """Why :func:`require_readable_capsule` would refuse *capsule_dir*, or None."""
    if not capsule_dir.is_dir():
        return None
    if not seal_checked and (problem := unusable_seal_problem(capsule_dir)) is not None:
        return problem
    if os.path.lexists(capsule_dir / SEALED_ENVELOPE):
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
            return None  # *seal_checked*, or refused above
        return f"damaged capsule: {exc.rel} is not a readable manifest: {capsule_dir}"
    return None


def warn_skipped_lines(capsule_dir: Path, names: Sequence[str], missing_from: str) -> None:
    """Warn on stderr about each of *names* with lines that are not in *missing_from*."""
    echo_skipped_lines(capsule_dir, count_skipped_lines(capsule_dir, *names), missing_from)


def echo_components_left_out(capsule_dir: Path, datasets: int, others: int) -> None:
    """Warn on stderr about the components that did not fit the AI-BOM."""
    for what, count in (("datasets", datasets), ("other components", others)):
        if count:
            typer.echo(
                f"warning: {capsule_dir}: {what} not in the AI-SBOM, which would be "
                f"too large to read: {count}",
                err=True,
            )


def echo_skipped_lines(
    capsule_dir: Path, skipped: Mapping[str, int], missing_from: str
) -> None:
    """:func:`warn_skipped_lines` for lines the reader counted itself.

    Never on stdout, which can be the report, and never an exit: the rest was reported.
    """
    for note in skipped_lines_notes(skipped, missing_from):
        typer.echo(f"warning: {capsule_dir}: {note}", err=True)
