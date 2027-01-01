from __future__ import annotations

from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric._safe_path import named_directory
from novafabric.cli._capsule_check import require_readable_capsule
from novafabric.cli._markup import safe

console = Console(emoji=False)


def export_rocrate_cmd(
    capsule_dir: Annotated[
        Path,
        typer.Argument(help="Capsule directory to package as RO-Crate v1.1"),
    ],
    output: Annotated[
        Optional[str],
        typer.Option(
            "--output",
            "-o",
            help="Output ZIP file path (default: <capsule_dir>.rocrate.zip)",
        ),
    ] = None,
    allow_unsafe_skips: Annotated[
        bool,
        typer.Option(
            "--allow-unsafe-skips",
            help=(
                "Permit export when redaction-proof.json records unsafe_skips or is "
                "not usable (as nova export-blob)."
            ),
        ),
    ] = False,
) -> None:
    """Export a capsule as an RO-Crate v1.1 ZIP archive.

    RO-Crate (Research Object Crate) is a W3C community standard for
    packaging research data with structured metadata. Use for publishing
    runs to scientific repositories or data archives.

    The crate holds every regular file of the capsule, subfolders included, as
    they are. What is left out (files added after sealing, special files, names
    no archive can hold) is printed and recorded in the crate metadata. The
    crate carries no checksums or signature of its own.

    A capsule holding a symbolic link is refused (exit 1, nothing written):
    the export never follows a link. So is a capsule whose redaction-proof.json
    is missing, unusable or records unsafe_skips, unless --allow-unsafe-skips.

    Scope: single capsule.

    \b
    Examples:
      nova export-rocrate path/to/my-capsule/
      nova export-rocrate path/to/my-capsule/ --output my-run.crate.zip
    """
    from novafabric._capsule_fs import CapsuleEntryError
    from novafabric.compliance.export._redaction_gate import UnsafeSkipsExportError
    from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError
    from novafabric.compliance.export.ro_crate import export_ro_crate

    named = named_directory(capsule_dir)
    out_path = Path(output) if output else named.parent / f"{named.name}.rocrate.zip"

    require_readable_capsule(capsule_dir, "nova export-rocrate", seal_checked=True)
    try:
        written = export_ro_crate(
            capsule_dir,
            out_path,
            allow_unsafe_skips=allow_unsafe_skips,
            chosen=bool(output),
        )
    except (
        FileNotFoundError,
        NotADirectoryError,
        CapsuleEntryError,
        CapsuleSealInvalidError,
        UnsafeSkipsExportError,
    ) as exc:
        # CapsuleEntryError: the capsule holds a symlink, never followed.
        console.print(f"[red]x[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc

    console.print(f"[green]✓[/green] RO-Crate v1.1 written to {safe(written)}")
