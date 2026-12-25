"""How a command writes a new ``capsule.yaml`` into a stored capsule, and what it prints.

``nova consent``, ``nova insurance``, ``nova provenance`` and ``nova science`` add a facet to
a capsule that is already evidence. The limits and the audit entry are those of
:func:`~novafabric.capsule._recorded_manifest.write_recorded_manifest`.
"""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console

from novafabric.capsule._manifest_write import UNSEAL_WARNING, is_sealed
from novafabric.capsule._recorded_manifest import write_recorded_manifest

#: Changed, but the audit log did not take the entry. ``nova redact`` exits the same.
EXIT_UNRECORDED = 1


def rewrite_manifest(capsule_dir: Path, text: str, *, force_unseal: bool, command: str) -> None:
    """Replace ``capsule.yaml`` with *text*, recorded as one ``capsule.rewrite`` entry.

    Warns on stderr when a seal was overridden. When the entry fails after the change, the
    record is printed there and the command exits :data:`EXIT_UNRECORDED`.

    Raises:
        ManifestWriteError: nothing was changed; see ``write_recorded_manifest``.
    """
    from novafabric.audit._rewrite import RewriteUnrecordedError  # noqa: PLC0415

    sealed = is_sealed(capsule_dir)
    unrecorded: RewriteUnrecordedError | None = None
    try:
        write_recorded_manifest(
            capsule_dir, text, command=command, actor="cli-user", force_unseal=force_unseal
        )
    except RewriteUnrecordedError as exc:
        unrecorded = exc
    if sealed:
        Console(emoji=False, stderr=True).print(
            UNSEAL_WARNING, style="bold red", markup=False, highlight=False, soft_wrap=True
        )
    if unrecorded is not None:
        typer.echo(f"Error: {unrecorded}", err=True)  # plain: the record is JSON
        raise typer.Exit(EXIT_UNRECORDED)
