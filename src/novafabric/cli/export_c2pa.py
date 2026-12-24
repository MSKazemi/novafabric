from __future__ import annotations

from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric.cli._markup import safe

console = Console()


def export_c2pa_cmd(
    capsule_dir: Annotated[
        Path,
        typer.Argument(help="Capsule directory to export as C2PA manifest"),
    ],
    output: Annotated[
        Optional[str],
        typer.Option(
            "--output",
            "-o",
            help=(
                "Output JSON file path (default: <capsule_dir>/c2pa-manifest.json; "
                "a sealed capsule needs a path outside it). "
                "Never written through a symlink; inside the capsule a planted link "
                "or hard link is replaced."
            ),
        ),
    ] = None,
    training_mining: Annotated[
        bool,
        typer.Option(
            "--training-mining/--no-training-mining",
            help="Include c2pa.training-mining: notAllowed assertion (opt-in)",
        ),
    ] = False,
) -> None:
    """Export a C2PA v2.3 provenance manifest from a capsule.

    Writes an unsigned C2PA-shaped JSON manifest that records the AI origin of
    a run's output. It can support EU AI Act Art.50 transparency work (from
    2026-08-02); it is not a signed C2PA Content Credential, does not mark the
    output itself, and does not by itself meet Art.50.

    Scope: single capsule.

    \b
    Examples:
      nova export-c2pa path/to/my-capsule/
      nova export-c2pa path/to/my-capsule/ --output manifest.c2pa.json
    """
    from novafabric._capsule_fs import CapsuleEntryError
    from novafabric.capsule._manifest_write import SealedCapsuleError
    from novafabric.cli._sealed_output import refuse_default_in_sealed_capsule
    from novafabric.evidence.c2pa_exporter import export_c2pa

    out_path = Path(output) if output else capsule_dir / "c2pa-manifest.json"
    if not output:  # a named --output is checked for every command
        refuse_default_in_sealed_capsule(capsule_dir, out_path.name)

    try:
        written = export_c2pa(
            capsule_dir, out_path, include_training_mining=training_mining
        )
    except SealedCapsuleError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except (FileNotFoundError, ValueError, CapsuleEntryError) as exc:
        # CapsuleEntryError: a link or special file at the output, or a linked
        # directory on its path inside the capsule -- never written through.
        console.print(f"[red]x[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc

    console.print(f"[green]✓[/green] C2PA manifest written to {safe(written)}")
    console.print(
        "[dim]Note: manifest is structurally valid for TSP signing. "
        "C2PA hard-binding requires enrollment with a C2PA-certified Trust Service Provider.[/dim]"
    )
