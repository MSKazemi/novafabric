"""nova assure — OWASP Top 10 for LLM evidence report (E-10)."""
from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from rich.console import Console
from rich.table import Table

from novafabric.cli._markup import safe as escape

if TYPE_CHECKING:
    from novafabric.assure.models import AssuranceReport

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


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
    "digests_match": "the seal verifies and the sealed evidence digests match the files",
    # Only older reports carry it; such a seal is now ``unbound_evidence``.
    "no_digests": "the seal records no evidence digests, so no file was checked — not a pass",
    "digest_mismatch": "[red bold]FAIL[/red bold] — the capsule differs from what was sealed",
    "seal_invalid": "[red bold]FAIL[/red bold] — the seal does not verify",
    "unbound_evidence": "[red bold]FAIL[/red bold] — the seal does not cover evidence read here",
    "unverifiable": "[red bold]FAIL[/red bold] — the seal, or its removal, cannot be checked",
}


def _print_integrity(report: AssuranceReport) -> None:
    # The labels are literal markup; nothing from the capsule is in this string.
    console.print(
        "Integrity: " + _INTEGRITY_LINES[report.integrity], soft_wrap=True, highlight=False
    )
    for line in report.integrity_detail:
        console.print("  " + _encodable(line), soft_wrap=True, highlight=False, markup=False)


def _print_not_covered(report: AssuranceReport) -> None:
    if not report.not_covered_by_seal:
        return
    verdict = (
        "[red bold]FAIL[/red bold] (--strict)"
        if report.strict
        else "not a failure without --strict"
    )
    console.print(
        f"Not covered by the seal: {verdict} — files the seal does not cover,"
        " so no check counted them as sealed evidence:",
        soft_wrap=True,
        highlight=False,
    )
    for name in report.not_covered_by_seal:
        console.print("  " + _encodable(name), soft_wrap=True, highlight=False, markup=False)


def _print_signer(report: AssuranceReport) -> None:
    if report.signer_trust == "not_checked":
        return
    note = (
        " — no trust anchor vouches for who signed"
        if report.signer_trust == "self-asserted"
        else ""
    )
    console.print(
        f"Signer: {report.signer_trust}{note}", soft_wrap=True, highlight=False, markup=False
    )


def _print_strict(report: AssuranceReport) -> None:
    if not report.strict:
        return
    if not report.strict_refusals:
        console.print("Strict: nothing further to refuse", highlight=False)
        return
    console.print("Strict: [red bold]FAIL[/red bold]", highlight=False)
    for refusal in report.strict_refusals:
        console.print(
            f"  {refusal.code}: {refusal.reason}", soft_wrap=True, highlight=False, markup=False
        )


def _print_completeness(report: AssuranceReport) -> None:
    line = (
        "[red bold]FAIL[/red bold] — evidence is missing or unreadable"
        if report.completeness == "incomplete"
        else "unknown — a capsule cannot show that every event of the run was recorded"
    )
    console.print("Completeness: " + line, soft_wrap=True, highlight=False)
    for gap in report.completeness_detail:
        console.print("  " + _encodable(gap), soft_wrap=True, highlight=False, markup=False)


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
        typer.Argument(help="Path to a capsule directory."),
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
    strict: Annotated[
        bool,
        typer.Option(
            "--strict",
            help=(
                "Also fail (exit 1) on an unsealed capsule, a signer no configured ca_bundle"
                " vouches for, a file the seal does not cover, or a suspected attack recorded"
                " as allowed."
            ),
        ),
    ] = False,
) -> None:
    """Run OWASP Top 10 for LLMs evidence checks against a capsule.

    One check per OWASP LLM Top 10 (2025) category, each reading only what the
    capsule records. SKIP means not assessed. LLM08 and LLM09 never pass, and
    LLM01 never passes: it fails or warns only on a recorded injection or
    jailbreak attempt that was allowed. A sealed capsule fails if its seal does
    not verify, its files differ from what was sealed, or a file the checks read
    is outside the seal. No signer is required without --strict: the report says
    who vouches for it, and nova verify --ca-bundle requires yours. A capsule with
    an unreadable or missing record fails as incomplete; completeness is otherwise
    unknown.

    Exits 0 if nothing fails, so exit 0 does not mean every category was
    assessed. Exits 1 if a check, the seal check or completeness fails, a
    --require check is not PASS, or --strict refuses the capsule.
    Exits 2 (no report) for an unknown --require id, or an evidence file that
    is present but unusable (a link, FIFO, directory, or content that does not
    parse).

    A file added after sealing is listed as not covered by the seal; a check that
    would rest on it is skipped, and the run still exits 0.

    --strict exits 1 on such a file, and also on a capsule with no seal, a seal
    whose signer no ca_bundle in novaseal.yaml vouches for, and a suspected
    jailbreak recorded as allowed. strict_refusals (--format json) gives each
    reason. It cannot see an event that was never written, or tell that a capsule
    is of another run than the one you expect.

    Scope: single capsule.

    \b
    Examples:
      nova assure path/to/my-capsule/
      nova assure --format json path/to/my-capsule/
      nova assure --require LLM02,LLM05 path/to/my-capsule/
      nova assure --strict path/to/my-capsule/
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
    report.strict = strict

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
    _print_not_covered(report)
    _print_signer(report)
    _print_completeness(report)
    _print_strict(report)
    if report.required_not_passed:
        statuses = {r.check_id: r.status.value for r in report.results}
        unmet = ", ".join(
            f"{i} ({statuses.get(i, 'absent')})" for i in report.required_not_passed
        )
        console.print(
            "Required but not PASS: " + _encodable(unmet), soft_wrap=True, markup=False
        )
    if not strict:  # --strict does require a signer the configured CA vouches for
        console.print(
            "nova assure pins no signer; run nova verify --ca-bundle to require yours.",
            soft_wrap=True,
            highlight=False,
        )

    if _exit_code(report):
        raise typer.Exit(1)
