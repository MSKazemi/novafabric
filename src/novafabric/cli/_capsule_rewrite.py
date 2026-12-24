"""The one way a command writes a new ``capsule.yaml`` into a stored capsule.

``nova consent``, ``nova insurance``, ``nova provenance`` and ``nova science`` add a facet to
a capsule that is already evidence. Each such write follows legal holds and WORM locks and
leaves one entry in the audit log, as ``nova redact`` does.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import typer
from rich.console import Console

from novafabric.capsule._manifest_write import (
    UNSEAL_WARNING,
    ManifestWriteError,
    check_manifest_writable,
    write_capsule_manifest,
)

#: Changed, but the audit log did not take the entry. ``nova redact`` exits the same.
EXIT_UNRECORDED = 1


def rewrite_manifest(capsule_dir: Path, text: str, *, force_unseal: bool, command: str) -> None:
    """Replace ``capsule.yaml`` with *text*, recorded as one ``capsule.rewrite`` entry.

    Warns on stderr when a seal was overridden. When the entry fails after the change, the
    record is printed there and the command exits :data:`EXIT_UNRECORDED`.

    Raises:
        ManifestWriteError: nothing was changed: the capsule is sealed and *force_unseal*
            is not set, a path in it is not safe to write, a legal hold or WORM lock
            covers it or cannot be read, or the audit log cannot take the entry.
    """
    from novafabric.audit._rewrite import (  # noqa: PLC0415
        RewriteNotRecordableError,
        RewriteUnrecordedError,
        recorded_rewrite,
    )
    from novafabric.server.capsule_delete import (  # noqa: PLC0415 - heavy
        DeleteBlockedError,
        check_rewritable,
    )

    capsule = capsule_dir
    if capsule.name in ("", ".."):  # ``.``: a lock is looked up by the directory's name
        capsule = Path(os.path.realpath(capsule_dir))
    sealed = check_manifest_writable(capsule, force_unseal=force_unseal)
    try:
        check_rewritable(capsule)
    except DeleteBlockedError as exc:
        raise ManifestWriteError(f"{exc} Nothing was changed.") from exc
    unrecorded: RewriteUnrecordedError | None = None
    try:
        with recorded_rewrite(capsule, command=command, actor="cli-user") as details:
            details["replaced_manifest_sha256"] = _sha256_of(capsule / "capsule.yaml")
            details["seal_overridden"] = sealed
            write_capsule_manifest(capsule, text, force_unseal=force_unseal)
    except RewriteNotRecordableError as exc:
        raise ManifestWriteError(f"nothing was changed: {exc}") from exc
    except RewriteUnrecordedError as exc:
        unrecorded = exc
    if sealed:
        Console(stderr=True).print(
            UNSEAL_WARNING, style="bold red", markup=False, highlight=False, soft_wrap=True
        )
    if unrecorded is not None:
        typer.echo(f"Error: {unrecorded}", err=True)  # plain: the record is JSON
        raise typer.Exit(EXIT_UNRECORDED)


def _sha256_of(manifest: Path) -> str | None:
    """The digest of the manifest that is replaced, or None when there is none."""
    try:
        return hashlib.sha256(manifest.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None
