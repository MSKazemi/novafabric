# src/novafabric/cli/asset.py
"""``nova asset`` sub-command group — asset lifecycle operations.

Currently exposes:

    nova asset diff <name>@<v1> <name>@<v2>

        Produce a unified diff of the spec YAML/JSON for two registered
        versions of the same asset.  The diff is rendered to stdout in
        unified-diff format so it can be piped to downstream tools or
        captured in CI logs.
"""
from __future__ import annotations

import difflib
import json
from typing import Annotated

import typer
from rich.console import Console

from novafabric._stored_record import StoredRecordError, named_record
from novafabric.cli._markup import safe
from novafabric.registry.service import (
    AssetNotFoundError,
    asset_spec,
    get_asset,
    latest_selector_note,
)
from novafabric.registry.spec_diff import spec_field_diff

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

asset_app = typer.Typer(
    name="asset",
    help="Asset lifecycle operations (diff, etc.)",
    no_args_is_help=True,
)


def _parse_ref(ref: str) -> tuple[str, str]:
    """Split ``name@version`` into ``(name, version)``.

    Raises :class:`typer.BadParameter` if ``@`` is absent.
    """
    if "@" not in ref:
        raise typer.BadParameter(
            f"Invalid asset ref {ref!r}: expected name@version format",
            param_hint="ref",
        )
    name, version = ref.rsplit("@", 1)
    return name, version


@asset_app.command("diff")
def asset_diff_cmd(
    ref_a: Annotated[
        str,
        typer.Argument(help="First asset ref in name@version form"),
    ],
    ref_b: Annotated[
        str,
        typer.Argument(help="Second asset ref in name@version form"),
    ],
    unified: Annotated[
        int,
        typer.Option("--unified", "-U", help="Lines of context in unified diff output"),
    ] = 3,
    output_format: Annotated[
        str,
        typer.Option(
            "--output-format",
            help="Output format: unified (default) or json; any other value prints unified.",
        ),
    ] = "unified",
) -> None:
    """Show a unified diff of the spec JSON for two registered asset versions.

    Usually two versions of the same asset (name@v1 vs name@v2); the names are
    not required to match. Exits 1 when the specs differ, and 2 when an asset
    is not registered or cannot be read, so nothing was compared.

    Scope: two asset versions.

    \b
    Examples:
      nova asset diff my-agent@v1.0 my-agent@v1.1
    """
    name_a, version_a = _parse_ref(ref_a)
    name_b, version_b = _parse_ref(ref_b)

    try:
        asset_a = get_asset(name_a, version_a)
        asset_b = get_asset(name_b, version_b)
        spec_a, spec_b = asset_spec(asset_a), asset_spec(asset_b)
    except AssetNotFoundError as exc:
        console.print(f"[red]{safe(exc)}[/red]")
        # As `nova diff` does: 1 is kept for "the specs differ".
        err_console.print("Nothing was compared.", markup=False, soft_wrap=True)
        raise typer.Exit(code=2)
    except StoredRecordError as exc:
        typer.echo(f"error: {named_record(exc)}\nNothing was compared.", err=True)
        raise typer.Exit(code=2) from None

    for name, version, asset in ((name_a, version_a, asset_a), (name_b, version_b, asset_b)):
        note = latest_selector_note(name, version, asset["version"])
        if note:
            err_console.print(note, markup=False, highlight=False, soft_wrap=True)

    lines_a = json.dumps(spec_a, indent=2, sort_keys=True).splitlines(keepends=True)
    lines_b = json.dumps(spec_b, indent=2, sort_keys=True).splitlines(keepends=True)

    if output_format == "json":
        # Structured output: field-level changes only
        added, removed, changed = spec_field_diff(spec_a, spec_b)
        typer.echo(
            json.dumps(
                {
                    "ref_a": ref_a,
                    "ref_b": ref_b,
                    "identical": not (added or removed or changed),
                    "added": added,
                    "removed": removed,
                    "changed": changed,
                },
                indent=2,
            )
        )
        if added or removed or changed:
            raise typer.Exit(code=1)
        return

    # Unified diff output (default)
    diff_lines = list(
        difflib.unified_diff(
            lines_a,
            lines_b,
            fromfile=ref_a,
            tofile=ref_b,
            n=unified,
        )
    )

    if not diff_lines:
        console.print("[green]No differences found.[/green]")
        return

    for line in diff_lines:
        # Colour the diff for terminals that support it; Rich strips codes
        # when the output is not a TTY. soft_wrap: a wrapped line has no +/- prefix,
        # so the output was no longer a diff.
        stripped = line.rstrip("\n")
        if stripped.startswith("+++") or stripped.startswith("---"):
            console.print(f"[bold]{safe(stripped)}[/bold]", soft_wrap=True)
        elif stripped.startswith("+"):
            console.print(f"[green]{safe(stripped)}[/green]", soft_wrap=True)
        elif stripped.startswith("-"):
            console.print(f"[red]{safe(stripped)}[/red]", soft_wrap=True)
        elif stripped.startswith("@@"):
            console.print(f"[cyan]{safe(stripped)}[/cyan]", soft_wrap=True)
        else:
            console.print(safe(stripped), soft_wrap=True)

    raise typer.Exit(code=1)
