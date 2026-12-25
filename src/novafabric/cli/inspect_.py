from __future__ import annotations

import json

import typer
from rich.console import Console
from rich.panel import Panel

from novafabric.cli._markup import literal, safe
from novafabric.registry.service import (
    AssetNotFoundError,
    get_asset,
    latest_selector_note,
)

console = Console(emoji=False)


def inspect_cmd(
    asset_ref: str = typer.Argument(..., help="Asset reference: name@version or name"),
) -> None:
    """Show complete metadata for a registered asset version.

    Scope: single asset.

    \b
    Examples:
      # Inspect the latest version
      nova inspect my-agent

      # Inspect a specific version
      nova inspect my-agent@v1.2
    """
    if "@" in asset_ref:
        name, version = asset_ref.rsplit("@", 1)
    else:
        name, version = asset_ref, None

    try:
        asset = get_asset(name, version)
    except AssetNotFoundError as exc:
        console.print(f"[red]{safe(exc)}[/red]")
        raise typer.Exit(code=1)

    note = latest_selector_note(name, version, asset["version"])
    if note:
        typer.echo(note, err=True)

    spec_data = json.loads(asset.get("spec_json", "{}"))
    lines = []
    for k, v in asset.items():
        if k == "spec_json":
            continue
        lines.append(f"[bold]{safe(k)}:[/bold] {safe(v)}")
    for k in ("description", "dependencies", "external_refs"):
        value = spec_data.get(k)
        if value:
            shown = value if isinstance(value, str) else json.dumps(value, indent=2)
            lines.append(f"[bold]{k}:[/bold] {safe(shown)}")
    lines.append("[bold]spec:[/bold]")
    lines.append(safe(json.dumps(spec_data.get("spec", {}), indent=2)))

    console.print(
        Panel("\n".join(lines), title=literal(f"{asset['name']}@{asset['version']}"))
    )
