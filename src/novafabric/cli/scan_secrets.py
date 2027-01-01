from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Any, NoReturn

import typer
from rich.console import Console
from rich.table import Table

from novafabric._capsule_fs import read_required_capsule_member
from novafabric._command_line import nova_command
from novafabric.cli._markup import safe
from novafabric.cli._markup import safe as escape

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

_SEVERITY_ORDER = ["critical", "high", "medium", "low", "info"]


class ScanSeverity(str, Enum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"
    info = "info"


def _severity_at_or_above(threshold: str, severity: str) -> bool:
    return _SEVERITY_ORDER.index(severity) <= _SEVERITY_ORDER.index(threshold)


def scan_secrets_cmd(
    capsule_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        dir_okay=True,
        resolve_path=True,
        help="Path to a Run Capsule directory.",
    ),
    fail_on: ScanSeverity | None = typer.Option(
        None,
        "--fail-on",
        help=(
            "Exit 2 if any finding at or above this severity is found "
            "(exit 1 means the redaction proof is missing, malformed or not covered "
            "by the capsule's seal, or the seal does not verify)."
        ),
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the full redaction proof as JSON to stdout. No human formatting.",
    ),
) -> None:
    """Report secrets and PII findings in a capsule's redaction log (read-only).

    Reads redaction-proof.json and displays all flagged findings. Use
    --fail-on to block CI pipelines when findings exceed a threshold.

    A replay result directory also holds replay_result.yaml: it is read with the
    same rules, and its findings count for --fail-on.

    Scope: single capsule or replay result directory.

    \b
    Examples:
      nova scan-secrets path/to/my-capsule/
      nova scan-secrets path/to/my-capsule/ --fail-on high
    """
    from novafabric.capture.seal_scan import (  # noqa: PLC0415
        REPLAY_RESULT_FILE,
        scan_replay_result,
    )

    replay_findings, replay_unread = scan_replay_result(capsule_dir)
    proof_path = capsule_dir / "redaction-proof.json"
    if not proof_path.exists():
        console.print(
            f"[red]✗[/red] missing redaction-proof.json in {escape(capsule_dir)}\n"
            f"  hint: run `{safe(nova_command('nova redact', capsule_dir))}` to scan and redact.",
            soft_wrap=True,
        )
        _report_replay_result(replay_findings, replay_unread)
        if fail_on is not None and any(
            _severity_at_or_above(fail_on.value, f["severity"]) for f in replay_findings
        ):
            raise typer.Exit(code=2)
        raise typer.Exit(code=1)

    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError.
    capsule_text = (
        read_required_capsule_member(proof_path, operation="nova scan-secrets") or ""
    )
    try:
        proof = json.loads(capsule_text)
    except (json.JSONDecodeError, RecursionError) as exc:
        reason = exc.msg if isinstance(exc, json.JSONDecodeError) else "nested too deeply"
        _fail_malformed(capsule_dir, f"not valid JSON ({reason})")
    problem = _proof_problem(
        proof, reads_findings=fail_on is not None or not json_output, human=not json_output
    )
    if problem is not None:
        _fail_malformed(capsule_dir, problem)

    from novafabric.capture.seal_scan import scan_outside_seal  # noqa: PLC0415
    from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        named_files,
        redaction_proof_not_covered,
    )

    # The proof says nothing about a file added or edited after it was sealed.
    outside = scan_outside_seal(capsule_dir)
    uncovered = redaction_proof_not_covered(capsule_dir)
    failed = broken_seal(capsule_dir)
    if failed.status:
        err_console.print(
            "[red]✗[/red] the capsule's seal does not verify "
            f"(reason: {escape(str(failed.reason))}): "
            f"run `{safe(nova_command('nova verify', capsule_dir))}`",
            soft_wrap=True,
        )
    if uncovered:
        # stderr: under --json, stdout carries only the proof.
        err_console.print(
            "[yellow]⚠[/yellow] the seal does not cover redaction-proof.json: "
            "what it reports is not evidence",
            soft_wrap=True,
        )

    if json_output:
        shown = proof | failed.fields()
        if outside.added or outside.tampered:
            shown = shown | {
                "outside_seal": {
                    "added": list(outside.added),
                    "tampered": list(outside.tampered),
                    "findings": outside.findings,
                    "not_scanned": list(outside.not_scanned),
                }
            }
        if replay_findings or replay_unread:
            shown = shown | {
                "replay_result": {"findings": replay_findings, "not_scanned": replay_unread}
            }
        typer.echo(json.dumps(shown, indent=2))
        # When --json is set, --fail-on still gates exit code.
    else:
        _render_human(
            proof | {"findings": [*proof["findings"], *replay_findings]}
            if replay_findings else proof,
            capsule_dir,
        )
    if replay_unread:
        err_console.print(
            f"[yellow]⚠[/yellow] not scanned {safe(REPLAY_RESULT_FILE)}", soft_wrap=True
        )
    if outside.tampered:
        err_console.print(
            "[red]✗[/red] tampered: changed since sealing "
            f"{escape(named_files(outside.tampered))}",
            soft_wrap=True,
        )
    if outside.added:
        err_console.print(
            "[yellow]⚠[/yellow] added after sealing, outside the seal "
            f"{escape(named_files(outside.added))}: scanned now",
            soft_wrap=True,
        )
    if outside.not_scanned:
        err_console.print(
            f"[yellow]⚠[/yellow] not scanned {escape(named_files(outside.not_scanned))}",
            soft_wrap=True,
        )
    for finding in outside.findings:
        err_console.print(
            f"  [yellow]![/yellow] outside the seal: {escape(finding['severity'])} "
            f"{escape(finding['rule_id'])} in {escape(finding['target_ref'])}",
            soft_wrap=True,
        )

    if fail_on is not None:
        threshold = fail_on.lower()
        if threshold not in _SEVERITY_ORDER:
            console.print(
                f"[red]✗[/red] invalid --fail-on value: {escape(repr(fail_on))}; "
                f"expected one of {escape(_SEVERITY_ORDER)}"
            )
            raise typer.Exit(code=1)
        triggers = [
            f for f in [*proof["findings"], *outside.findings, *replay_findings]
            if _severity_at_or_above(threshold, f["severity"])
        ]
        if triggers:
            if not json_output:
                console.print(
                    f"[red]✗[/red] {len(triggers)} finding(s) at or above "
                    f"severity={escape(threshold)}"
                )
            raise typer.Exit(code=2)
        if (failed.status or uncovered or outside.tampered or outside.not_scanned
                or replay_unread):
            # A gate must not turn green over a seal that fails, on a proof that was
            # never sealed, on tampered files, or over files nothing scanned.
            raise typer.Exit(code=1)


def _report_replay_result(findings: list[dict[str, Any]], unread: bool) -> None:
    """What ``replay_result.yaml`` holds, when there is no proof to report beside it."""
    for finding in findings:
        err_console.print(
            f"  [yellow]![/yellow] {escape(finding['severity'])} "
            f"{escape(finding['rule_id'])} in {escape(finding['target_ref'])}",
            soft_wrap=True,
        )
    if unread:
        err_console.print("[yellow]⚠[/yellow] not scanned replay_result.yaml", soft_wrap=True)


#: Finding fields the human table reads.
_TABLE_FIELDS = ("rule_id", "target_ref", "redaction_strategy")


def _fail_malformed(capsule_dir: Path, problem: str) -> NoReturn:
    """Exit 1 (invalid input) on a proof this command cannot read, never a traceback."""
    # stderr: under --json, stdout carries only the proof.
    err_console.print(
        f"[red]✗[/red] malformed redaction-proof.json in {escape(str(capsule_dir))}: "
        f"{escape(problem)}",
        soft_wrap=True,
    )
    raise typer.Exit(code=1)


def _proof_problem(proof: Any, *, reads_findings: bool, human: bool) -> str | None:
    """Why *proof* cannot be read by this command, or ``None`` when it can.

    The proof must be a JSON object. When the findings are read (the human
    view, or ``--fail-on``), each must be an object with a known severity: an
    unknown one can neither be ranked nor gated, so the proof is refused, never
    read as below the threshold. The human table also needs its text fields.
    """
    if not isinstance(proof, dict):
        return "not a JSON object"
    if not reads_findings:
        return None
    findings = proof.get("findings")
    if not isinstance(findings, list):
        return "'findings' is not a list"
    for index, finding in enumerate(findings):
        if not isinstance(finding, dict):
            return f"findings[{index}] is not an object"
        if finding.get("severity") not in _SEVERITY_ORDER:
            return f"findings[{index}] has no known severity (expected one of {_SEVERITY_ORDER})"
        if human and not all(isinstance(finding.get(f), str) for f in _TABLE_FIELDS):
            return f"findings[{index}] lacks one of {list(_TABLE_FIELDS)}"
    return None


def _render_human(proof: dict[str, Any], capsule_dir: Path) -> None:
    # Counted from findings[], the list --fail-on gates on, so the summary
    # can never say "no findings" over a list that holds some.
    findings: list[dict[str, Any]] = proof["findings"]
    total = len(findings)
    by_sev = {s: sum(1 for f in findings if f["severity"] == s) for s in _SEVERITY_ORDER}
    run_id = escape(str(proof.get("capsule_run_id") or capsule_dir.name))

    if total == 0:
        console.print(f"[green]✓[/green] {run_id}: no findings")
        return

    console.print(
        f"[yellow]![/yellow] {run_id}: {escape(total)} findings "
        f"(critical={escape(by_sev['critical'])}, high={escape(by_sev['high'])}, "
        f"medium={escape(by_sev['medium'])}, low={escape(by_sev['low'])})"
    )

    table = Table(show_header=True, header_style="bold")
    table.add_column("rule_id")
    table.add_column("severity")
    table.add_column("target")
    table.add_column("strategy")
    for finding in proof["findings"]:
        # A cell is read as markup too, and these come from the capsule.
        table.add_row(
            safe(finding["rule_id"]),
            safe(finding["severity"]),
            safe(finding["target_ref"]),
            safe(finding["redaction_strategy"]),
        )
    console.print(table)
