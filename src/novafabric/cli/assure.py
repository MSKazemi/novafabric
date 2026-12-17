"""nova assure — OWASP Top 10 for LLM evidence report (E-10)."""
from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

if TYPE_CHECKING:
    from novafabric.assure.models import AssuranceReport

console = Console()
err_console = Console(stderr=True)


class AssureOutputFormat(str, Enum):
    rich = "rich"
    json = "json"


def _printable(text: str) -> str:
    """Capsule text made safe for Rich: no markup, no unencodable characters."""
    return escape(text.encode("utf-8", "replace").decode("utf-8"))


def _headline(report: AssuranceReport, summary: str) -> str:
    """The ``Overall:`` line, naming every check that was not assessed."""
    status = report.overall_status.value
    if not report.not_assessed:
        return f"Overall: [bold]{status}[/bold]  {summary}"
    gaps = _printable(", ".join(report.not_assessed))
    if status != "PASS":
        return f"Overall: [bold]{status}[/bold]  {summary}; not assessed: {gaps}"
    return (
        f"Overall: [bold yellow]PASS for {report.pass_count} of {len(report.results)}"
        f" checks[/bold yellow]; not assessed: {gaps}  {summary}"
    )


def assure_cmd(
    capsule_path: Annotated[
        Path,
        typer.Argument(help="Path to capsule directory (or run ID resolved via NOVAFABRIC_HOME)."),
    ],
    format: Annotated[
        AssureOutputFormat,
        typer.Option("--format", help="Output format."),
    ] = AssureOutputFormat.rich,
) -> None:
    """Run OWASP Top 10 for LLMs evidence checks against a capsule.

    One check per OWASP LLM Top 10 (2025) category, each reading only what the
    capsule records. SKIP means not assessed: LLM01 (prompt injection) is
    always SKIP. No check passes on a missing or invalid value, and LLM02 fails
    on a redaction proof that is unusable or belongs to another run. Exits 0 if
    no check fails (PASS, WARN or SKIP), so exit 0 does not mean every category
    was assessed; exits 1 if any check fails; exits 2 (no report) if an evidence
    file a check reads is present but unusable (a link, FIFO, directory, or
    content that does not parse). The seal is not verified here: use nova verify.

    Scope: single capsule.

    \b
    Examples:
      nova assure path/to/my-capsule/
      nova assure --format json path/to/my-capsule/
    """
    from novafabric.assure.checker import AssuranceChecker
    from novafabric.assure.models import CheckStatus

    if not capsule_path.exists():
        err_console.print(
            f"[red]Capsule directory not found:[/red] {escape(str(capsule_path))}", soft_wrap=True
        )
        raise typer.Exit(2)

    checker = AssuranceChecker()
    report = checker.check_all(capsule_path)

    if format == "json":
        data = report.model_dump(mode="json")
        print(json.dumps(data, indent=2))
        raise typer.Exit(0 if report.overall_status != CheckStatus.FAIL else 1)

    # Rich output
    status_colors = {
        "PASS": "[green]PASS[/green]",
        "FAIL": "[red bold]FAIL[/red bold]",
        "WARN": "[yellow]WARN[/yellow]",
        "SKIP": "[dim]SKIP[/dim]",
    }
    table = Table(
        title=f"OWASP LLM Assurance Report — {_printable(report.run_id)}",
        show_header=True,
    )
    table.add_column("Check")
    table.add_column("Category")
    table.add_column("Status", width=6)
    table.add_column("Message")

    for r in report.results:
        # Every cell is markup to Rich; ids and categories come from check classes,
        # which a caller of AssuranceChecker can supply, so they are escaped too.
        table.add_row(
            _printable(r.check_id),
            _printable(r.category),
            status_colors.get(r.status.value, r.status.value),
            _printable(r.message),  # may quote capsule values
        )

    console.print(table)
    summary = (
        f"({report.pass_count} pass / {report.warn_count} warn"
        f" / {report.fail_count} fail / {report.skip_count} skip)"
    )
    # PASS is also the status of a report that skipped checks, so it is never printed
    # alone beside a gap. One unwrapped line, so the gap cannot be cut from the verdict.
    console.print()
    console.print(_headline(report, summary), soft_wrap=True, highlight=False)

    if report.not_assessed:
        console.print(f"Not assessed: {_printable(', '.join(report.not_assessed))}")
    console.print(
        "nova assure does not verify the seal; run nova verify for integrity.", highlight=False
    )

    if report.overall_status == CheckStatus.FAIL:
        raise typer.Exit(1)
