from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric._capsule_incomplete import CAPTURE_INCOMPLETE_REASON
from novafabric._oneline import one_line
from novafabric._paths import default_capsule_dir
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_local_path

if TYPE_CHECKING:
    from novafabric.compliance.euaiact import EuAiActConfig

console = Console(emoji=False)

euaiact_app = typer.Typer(
    name="euaiact",
    help="EU AI Act Article 12 compliance: export structured logs for authority access requests.",
    no_args_is_help=True,
)


def _retention_line(cfg: EuAiActConfig) -> str:
    """One line separating the Act's log floor from the optional documentation horizon."""
    line = (
        f"Log retention floor: {cfg.log_retention_floor_months} months "
        "(Art. 19(1) / Art. 26(6))"
    )
    if cfg.documentation_retention_months is not None:
        line += (
            f"; documentation horizon applied: {cfg.documentation_retention_months} "
            "months (Art. 18(1), provider mode)"
        )
    return line


@euaiact_app.command("export")
def euaiact_export_cmd(
    from_date: Annotated[
        Optional[str],
        typer.Option(
            "--from",
            help="Start date ISO 8601 (inclusive, UTC). Default: no lower bound.",
        ),
    ] = None,
    to_date: Annotated[
        Optional[str],
        typer.Option(
            "--to",
            help="End date ISO 8601 (inclusive, UTC). Default: now.",
        ),
    ] = None,
    capsules_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--capsules-dir",
            help=(
                "Directory containing capsules. "
                "Default: $NOVAFABRIC_CAPSULE_DIR or $NOVAFABRIC_HOME/capsules."
            ),
        ),
    ] = None,
    output: Annotated[
        Optional[str],
        typer.Option("--output", "-o", help="Output file path. Default: stdout (JSON)."),
    ] = None,
    pretty: Annotated[
        bool,
        typer.Option(
            "--pretty/--no-pretty",
            help=(
                "Pretty-print Rich table to terminal instead of JSON on stdout. "
                "--output still writes the JSON file."
            ),
        ),
    ] = False,
) -> None:
    """Export a structured activity log for an EU AI Act authority access request.

    Art. 21(2) of the EU AI Act requires providers, on a reasoned request, to give
    the competent authority access to the automatically generated logs under their
    control.

    Scope: every capsule in the capsules directory that falls in the date range.
    A directory with no capsule.yaml gets no record; it is named on stderr.

    \b
    Examples:
      nova euaiact export --from 2026-01-01 --output euaiact-export.json
      nova euaiact export --capsules-dir ./capsules --pretty
    """
    require_local_path(capsules_dir, "--capsules-dir")
    from novafabric.compliance.euaiact import (
        EuAiActConfig,
        EuAiActExporter,
        parse_range_bound,
        skipped_summary,
    )

    cfg = EuAiActConfig()
    if not cfg.high_risk:
        console.print(
            "[yellow]![/yellow] NOVA_EUAIACT_HIGH_RISK is not set. "
            "Art.12 compliance mode is inactive — export proceeds anyway."
        )

    from_dt: datetime | None = None
    to_dt: datetime | None = None

    if from_date:
        try:
            from_dt = parse_range_bound(from_date)
        except ValueError:
            console.print(f"[red]x[/red] Invalid --from date: {escape(repr(from_date))}")
            raise typer.Exit(code=1)

    if to_date:
        try:
            to_dt = parse_range_bound(to_date, end=True)
        except ValueError:
            console.print(f"[red]x[/red] Invalid --to date: {escape(repr(to_date))}")
            raise typer.Exit(code=1)

    resolved_dir = (capsules_dir or default_capsule_dir()).resolve()
    # A mistyped path must not read as "no runs in this range". The default directory
    # may legitimately be absent (nothing captured yet).
    if capsules_dir is not None and not resolved_dir.is_dir():
        console.print(
            f"[red]x[/red] --capsules-dir is not a directory: {escape(str(capsules_dir))}"
        )
        raise typer.Exit(code=1)
    exporter = EuAiActExporter(resolved_dir)
    skipped: list[str] = []
    records = exporter.export(from_dt=from_dt, to_dt=to_dt, skipped=skipped)
    if skipped:
        # stderr: stdout may carry the JSON export, a list with no place for this.
        summary = skipped_summary(skipped, resolved_dir)
        more = " …" if summary["count"] > len(summary["names"]) else ""
        Console(emoji=False, stderr=True).print(
            f"Notice: not in this export, {escape(summary['reason'])}: {int(summary['count'])} "
            f"directory(ies): {escape(', '.join(summary['names']))}{escape(more)}",
            soft_wrap=True,
        )
        damaged = summary.get("damaged")
        if damaged:
            more = " …" if damaged["count"] > len(damaged["names"]) else ""
            shown = ", ".join(one_line(name, 255) for name in damaged["names"])
            Console(emoji=False, stderr=True).print(
                f"Warning: {int(damaged['count'])} of them may be damaged capsules (capsule "
                f"records or a seal but no capsule.yaml, or unreadable): "
                f"{escape(shown)}{escape(more)}",
                soft_wrap=True,
            )

    if not records:
        console.print("[yellow]![/yellow] No capsules found in the specified date range.")
        if output:
            # An empty list, so an earlier export left at this path is not taken
            # for the answer to this one.
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            Path(output).write_text("[]", encoding="utf-8")
        raise typer.Exit(code=0)

    incomplete = [str(r.get("run_id", "")) for r in records if "capture_incomplete" in r]
    payload = json.dumps(records, indent=2, default=str)
    if output:
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        Path(output).write_text(payload, encoding="utf-8")

    if pretty:
        table = Table(title=f"Art.12 Log Export — {len(records)} capsule(s)", show_lines=False)
        table.add_column("run_id", style="cyan", no_wrap=True, max_width=26)
        table.add_column("created_at", style="dim")
        table.add_column("status")
        table.add_column("logging_event_types")
        for rec in records:
            # Cells are markup to Rich, and these come from the capsules.
            event_types = rec.get("logging_event_type", []) + [
                f"unverified {hint['event_type']} ({hint['basis']})"
                for hint in rec.get("unverified_event_types", [])
            ]
            table.add_row(
                escape(str(rec.get("run_id", ""))[:26]),
                escape(rec.get("created_at", "")),
                escape(rec.get("status", ""))
                + (" (capture_incomplete)" if "capture_incomplete" in rec else ""),
                escape(", ".join(event_types)),
            )
        console.print(table)
        console.print(f"[dim]{escape(_retention_line(cfg))}[/dim]")
    elif not output:
        typer.echo(payload)

    # JSON on stdout carries the field; a notice there would break it.
    if incomplete and (pretty or output):
        console.print(
            f"  [yellow]Notice[/yellow]: {escape(CAPTURE_INCOMPLETE_REASON)} — "
            f"{len(incomplete)} capsule(s): {escape(', '.join(incomplete[:5]))}"
            f"{' …' if len(incomplete) > 5 else ''}"
        )

    if output:
        console.print(
            f"[green]✓[/green] Art.12 export written to {escape(output)} ({len(records)} records)"
        )


@euaiact_app.command("status")
def euaiact_status_cmd() -> None:
    """Show the EU AI Act Art. 12 configuration (from environment variables).

    Scope: local configuration.

    \b
    Examples:
      nova euaiact status
    """
    from novafabric.compliance.euaiact import EuAiActConfig

    cfg = EuAiActConfig()
    table = Table(title="EU AI Act Art.12 Configuration", show_header=False)
    table.add_column("Key", style="bold")
    table.add_column("Value")
    table.add_row(
        "NOVA_EUAIACT_HIGH_RISK",
        "[green]true[/green]" if cfg.high_risk else "[dim]false (inactive)[/dim]",
    )
    table.add_row(
        "NOVA_EUAIACT_PROVIDER",
        "[green]true[/green]" if cfg.provider_mode else "[dim]false (deployer mode)[/dim]",
    )
    table.add_row(
        "Log retention floor",
        f"{cfg.log_retention_floor_months} months (Art. 19(1) providers / Art. 26(6) deployers)",
    )
    table.add_row(
        "Documentation horizon",
        f"{cfg.documentation_retention_months} months "
        "(Art. 18(1) documentation, not logs; applied to capsules as policy)"
        if cfg.documentation_retention_months is not None
        else "[dim]not applied (set NOVA_EUAIACT_PROVIDER=true)[/dim]",
    )
    table.add_row("Applied retention", f"{cfg.retention_months} months")
    table.add_row(
        "Art.50 deadline",
        "2026-08-02",
    )
    console.print(table)
