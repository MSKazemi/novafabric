# src/novafabric/cli/lineage_root_cause.py
from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric._oneline import visible
from novafabric.cli._markup import safe
from novafabric.cli._path_arg import require_local_path
from novafabric.lineage._store import LineageStore
from novafabric.lineage.analytics.root_cause import (
    UnknownLineageRunError,
    rank_root_causes,
)

console = Console(emoji=False)


class RootCauseOutputFormat(str, Enum):
    text = "text"
    json = "json"


def root_cause_cmd(
    run_id: Annotated[
        str, typer.Argument(help="Run id whose upstream root cause to rank.")
    ],
    depth: Annotated[
        int, typer.Option("--depth", "-d", min=1, max=1000, help="Max provenance depth.")
    ] = 5,
    capsule_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--capsule-dir",
            help="Capsule storage dir: run status and error for the ranking, and "
            "ADR-0084 step-level taxonomy (defaults to none: lineage payload cues only).",
        ),
    ] = None,
    output: Annotated[
        RootCauseOutputFormat,
        typer.Option("--output", "-o", help="Output format."),
    ] = RootCauseOutputFormat.text,
) -> None:
    """Rank upstream lineage nodes by root-cause likelihood for a failed run.

    Experimental (ADR-0213). Combines error signals, recency decay, edge
    confidence, and failure correlation across sibling failed runs. Scores are
    relative ranking weights, not calibrated probabilities; with no error
    signal anywhere the command honestly reports no responsible node. Captured
    run nodes carry no status: without --capsule-dir upstream runs are reported
    as not checked.

    Scope: lineage graph (plus capsules when --capsule-dir is given).

    \b
    Examples:
      # Rank suspects for a failed run
      nova lineage root-cause 01HX...

      # Deeper walk, machine-readable
      nova lineage root-cause 01HX... --depth 8 --output json
    """
    require_local_path(capsule_dir, "--capsule-dir")
    store = LineageStore(read=True)
    try:
        report = rank_root_causes(
            store, run_id, depth=depth, capsule_dir=capsule_dir
        )
    except UnknownLineageRunError:
        console.print(f"[red]x[/red] Unknown run: {safe(visible(run_id))}")
        raise typer.Exit(code=1) from None

    if output == RootCauseOutputFormat.json:
        typer.echo(json.dumps(report.as_dict(), indent=2))
        return

    if not report.suspects:
        console.print(f"[dim]No upstream provenance for {safe(visible(run_id))}[/dim]")
        for note in report.notes:
            console.print(f"[dim]{safe(visible(note))}[/dim]")
        return

    if report.responsible is None and report.unchecked_runs:
        console.print(
            f"[yellow]![/yellow] {len(report.unchecked_runs)} run(s) upstream of "
            f"{safe(visible(run_id))} were not checked for errors — no responsible node."
        )
    elif report.responsible is None:
        console.print(
            f"[yellow]![/yellow] No error signal upstream of {safe(visible(run_id))} — "
            "no responsible node."
        )
    else:
        console.print(
            f"[bold]Most likely root cause:[/bold] "
            f"[cyan]{safe(visible(report.responsible.kind))}[/cyan]:"
            f"[yellow]{safe(visible(report.responsible.ref))}[/yellow] "
            f"(taxonomy: {safe(report.taxonomy.value)})",
            soft_wrap=True,
        )
    table = Table(title=f"Ranked suspects upstream of {safe(visible(run_id))}")
    table.add_column("kind", style="cyan")
    table.add_column("ref", style="yellow")
    table.add_column("score", justify="right")
    table.add_column("signals")
    for s in report.suspects:
        signals = "; ".join(s.signals) or "-"
        table.add_row(
            safe(visible(s.kind)), safe(visible(s.ref)), f"{s.score:.4f}", safe(visible(signals))
        )
    console.print(table)
    for note in report.notes:
        console.print(f"[dim]{safe(visible(note))}[/dim]")
