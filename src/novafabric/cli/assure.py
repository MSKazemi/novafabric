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


def _encodable(text: str) -> str:
    """Capsule text with no unencodable characters."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _printable(text: str) -> str:
    """Capsule text made safe for Rich: no markup, no unencodable characters."""
    return escape(_encodable(text))


_INTEGRITY_LINES = {
    "not_checked": "not checked",
    "unsealed": "unsealed — there is no seal to compare the files with",
    "digests_match": "sealed evidence digests match the files (signature not checked)",
    "no_digests": "sealed without evidence digests — files were not compared",
    "digest_mismatch": "[red bold]FAIL[/red bold] — the capsule differs from what was sealed",
    "unverifiable": "[red bold]FAIL[/red bold] — a seal is present but its digests cannot be read",
}


def _print_integrity(report: AssuranceReport) -> None:
    # The labels are literal markup; nothing from the capsule is in this string.
    console.print(
        "Integrity: " + _INTEGRITY_LINES[report.integrity], soft_wrap=True, highlight=False
    )
    for line in report.integrity_detail:
        console.print("  " + _encodable(line), soft_wrap=True, highlight=False, markup=False)


def _headline(report: AssuranceReport, summary: str) -> str:
    """The ``Overall:`` line, naming every check that was not assessed."""
    status = report.overall_status.value
    if not report.not_assessed:
        return f"Overall: [bold]{status}[/bold]  {summary}"
    gaps = _printable(", ".join(report.not_assessed))
    if status != "PASS":
        return f"Overall: [bold]{status}[/bold]  {summary}; not assessed: {gaps}"
    if not report.pass_count:
        return f"Overall: [bold yellow]Nothing assessed[/bold yellow]: {gaps}  {summary}"
    return (
        f"Overall: [bold yellow]PASS for {report.pass_count} of {len(report.results)}"
        f" checks[/bold yellow]; not assessed: {gaps}  {summary}"
    )


def _required_ids(values: list[str]) -> list[str]:
    """The check ids of every ``--require``; an unknown or empty one exits 2."""
    from novafabric.assure.checks import ALL_CHECKS

    known = [check.check_id for check in ALL_CHECKS]
    ids: list[str] = []
    for value in values:
        for token in value.split(","):
            check_id = token.strip().upper()
            if check_id not in known:
                # A typo must never become a requirement that is quietly not checked.
                err_console.print(
                    f"error: nova assure: --require {token.strip()!r} is not a check id"
                    f" ({known[0]} to {known[-1]})",
                    markup=False,
                    soft_wrap=True,
                )
                raise typer.Exit(2)
            if check_id not in ids:
                ids.append(check_id)
    return ids


def _exit_code(report: AssuranceReport) -> int:
    from novafabric.assure.models import CheckStatus

    failed = report.overall_status == CheckStatus.FAIL or report.required_not_passed
    return 1 if failed else 0


def assure_cmd(
    capsule_path: Annotated[
        Path,
        typer.Argument(help="Path to capsule directory (or run ID resolved via NOVAFABRIC_HOME)."),
    ],
    format: Annotated[
        AssureOutputFormat,
        typer.Option("--format", help="Output format."),
    ] = AssureOutputFormat.rich,
    require: Annotated[
        list[str] | None,
        typer.Option(
            "--require",
            help="Check ids that must be PASS, e.g. LLM02,LLM03. Repeatable; ids add up.",
        ),
    ] = None,
) -> None:
    """Run OWASP Top 10 for LLMs evidence checks against a capsule.

    One check per OWASP LLM Top 10 (2025) category, each reading only what the
    capsule records. SKIP means not assessed. LLM08 and LLM09 never pass, and
    LLM01 never passes: it fails or warns only on a recorded injection or
    jailbreak attempt that was allowed. A sealed capsule whose evidence digests
    do not match, or whose seal cannot be read, fails. That is not signature
    verification: the seal signature is not checked here, use nova verify.

    Exits 0 if nothing fails, so exit 0 does not mean every category was
    assessed. Exits 1 if a check or the digest comparison fails, or a --require
    check is not PASS. Exits 2 (no report) for an unknown --require id, or an
    evidence file that is present but unusable (a link, FIFO, directory, or
    content that does not parse).

    Scope: single capsule.

    \b
    Examples:
      nova assure path/to/my-capsule/
      nova assure --format json path/to/my-capsule/
      nova assure --require LLM02,LLM05 path/to/my-capsule/
    """
    from novafabric.assure.checker import AssuranceChecker

    required = _required_ids(require or [])
    if not capsule_path.exists():
        err_console.print(
            f"[red]Capsule directory not found:[/red] {escape(str(capsule_path))}", soft_wrap=True
        )
        raise typer.Exit(2)

    checker = AssuranceChecker()
    report = checker.check_all(capsule_path)
    report.required = required

    if format == "json":
        data = report.model_dump(mode="json")
        print(json.dumps(data, indent=2))
        raise typer.Exit(_exit_code(report))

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
    _print_integrity(report)
    if report.required_not_passed:
        statuses = {r.check_id: r.status.value for r in report.results}
        unmet = ", ".join(
            f"{i} ({statuses.get(i, 'absent')})" for i in report.required_not_passed
        )
        console.print(
            "Required but not PASS: " + _encodable(unmet), soft_wrap=True, markup=False
        )
    console.print(
        "nova assure does not verify the seal; run nova verify for integrity.", highlight=False
    )

    if _exit_code(report):
        raise typer.Exit(1)
