# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""nova audit — compliance control-mapping engine CLI."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric import _paths as _nf_paths
from novafabric._oneline import printable
from novafabric._safe_path import (
    PathEscapeError,
    UnsafePathSegmentError,
    publishing_file,
    safe_child,
)
from novafabric.cli._markup import safe
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_choice, require_directory
from novafabric.compliance.audit import (
    BUILT_IN_PROFILES,
    AuditEngine,
    ProfileValidationError,
    load_profile,
)
from novafabric.compliance.audit.models import COVERED_MEANING, AuditReport

console = Console(emoji=False)

app = typer.Typer(
    name="audit",
    help="Map capsule evidence to regulatory controls and report coverage gaps.",
    no_args_is_help=True,
)

_PROFILE_HELP = (
    "Compliance profile ID: "
    + ", ".join(BUILT_IN_PROFILES)
    + ". Or a path to a custom profile YAML."
)

_DataDirArg = Annotated[
    Optional[Path],  # noqa: UP045
    typer.Option(
        "--data-dir",
        "-d",
        help=(
            "Data root holding a capsules/ directory. Default: the capsules "
            "`nova capture` writes ($NOVAFABRIC_CAPSULE_DIR, else "
            "$NOVAFABRIC_HOME/capsules)."
        ),
    ),
]
_ProfileArg = Annotated[
    str,
    typer.Option("--profile", "-p", help=_PROFILE_HELP),
]
_RequireSealArg = Annotated[
    bool,
    typer.Option(
        "--require-seal",
        help=(
            "Score only files a verifying seal covers, also where sealing is not "
            "configured (it is always so where it is)"
        ),
    ),
]


def _resolve_dirs(data_dir: Optional[Path]) -> tuple[Path, Path]:  # noqa: UP045
    """``(data_root, capsules_dir)`` for *data_dir*, or capture's location when unset (M3).

    The old default, ``~/novafabric-data``, is a directory ``nova capture`` never
    writes, so a default audit scanned nothing. An explicit ``--data-dir`` keeps
    its meaning: a root that holds ``capsules/``.
    """
    if data_dir is None:
        return _nf_paths.nova_home(), _nf_paths.default_capsule_dir()
    # A mistyped root scans nothing, and the report and bundle look finished.
    require_directory(data_dir, "--data-dir", must_exist=True)
    return data_dir, data_dir / "capsules"


def _load_engine(
    data_dir: Optional[Path],  # noqa: UP045
    profile: str,
    capsule_id: str | None = None,
    *,
    require_seal: bool = False,
) -> AuditEngine:
    """Resolve profile and return an :class:`AuditEngine`.

    With *capsule_id* the engine scans that one capsule only, so its gaps are
    reported (and fail the gate) instead of being filtered out of a whole-tree scan.
    """
    try:
        ctrl_profile = load_profile(profile)
    except ProfileValidationError as exc:
        # L25: a malformed custom profile is a usage error (exit 2), not a traceback.
        console.print(f"[red]x[/red] {safe(exc)}", markup=True, highlight=False)
        raise typer.Exit(code=2) from exc
    except ValueError as exc:
        console.print(f"[red]x[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc
    root, capsules_dir = _resolve_dirs(data_dir)
    if capsule_id is None:
        return AuditEngine(
            data_dir=root, profile=ctrl_profile, capsules_dir=capsules_dir,
            require_seal=require_seal,
        )
    try:
        capsule = safe_child(capsules_dir, capsule_id, field="capsule id")
    except (UnsafePathSegmentError, PathEscapeError) as exc:
        console.print(f"[red]x[/red] {safe(exc)}", markup=True, highlight=False)
        raise typer.Exit(code=2) from exc
    if not capsule.is_dir():
        console.print(
            f"[red]x[/red] no capsule {escape(repr(capsule_id))} under {escape(capsules_dir)}",
            markup=True, highlight=False,
        )
        raise typer.Exit(code=2)
    return AuditEngine(
        data_dir=root, profile=ctrl_profile, capsules_dir=capsules_dir, capsule_paths=[capsule],
        require_seal=require_seal,
    )


def _status_colour(status: str) -> str:
    return {
        "covered": "green",
        "partial": "yellow",
        "missing": "red",
        "not_applicable": "dim",
    }.get(status, "white")


def _print_findings(report: AuditReport) -> None:
    """A capsule edited after sealing is tampering, not "no seal evidence".

    A blocking finding is an error line; a non-blocking one (``seal_unbound``: the seal
    verifies but cannot show edits to the evidence streams) is a notice.
    """
    unsealed = 0
    for finding in report.findings:
        if finding.code == "integrity_not_established":
            unsealed += 1  # one line for all: every capsule of an unsealed host has one
            continue
        label = "[red]Finding[/red]  " if finding.blocking else "[yellow]Notice[/yellow]   "
        console.print(
            f"  {label}: {escape(finding.code)} — capsule "
            f"{escape(finding.capsule_id)}: {escape(finding.message)}",
            soft_wrap=True,  # one finding, one line: a piped report is read by line
        )
    if unsealed:
        scored = (
            "not scored (seals are required)"
            if report.seal_required
            else "scored; --require-seal leaves them out"
        )
        console.print(
            f"  [yellow]Notice[/yellow]   : integrity_not_established — "
            f"{safe(unsealed)} capsule(s) without a seal; their files are {safe(scored)}",
            soft_wrap=True,
        )


def _print_report_summary(report: AuditReport) -> None:
    console.print(
        f"\n[bold]Audit Report[/bold]  [dim]{escape(report.report_id)}[/dim]"
    )
    console.print(
        f"  Profile  : [cyan]{escape(report.profile_name)}[/cyan]  "
        f"([dim]{escape(report.framework)} {escape(report.profile_id)}[/dim])"
    )
    console.print(f"  Data dir : {escape(report.data_dir)}")
    console.print(f"  Capsules : {escape(report.capsule_count)}")
    console.print(
        f"  Controls : {report.total_controls} total  "
        f"[green]{report.covered_controls} covered[/green]  "
        f"[yellow]{report.partial_controls} partial[/yellow]  "
        f"[red]{report.missing_controls} missing[/red]"
        + (
            f"  [dim]{report.not_captured_controls} not captured by this version[/dim]"
            if report.not_captured_controls
            else ""
        )
    )
    score_pct = f"{report.overall_score * 100:.1f}%"
    colour = "green" if report.overall_score >= 0.8 else (
        "yellow" if report.overall_score >= 0.5 else "red"
    )
    console.print(f"  Score    : [{escape(colour)}]{escape(score_pct)}[/{escape(colour)}]")
    if report.findings:
        _print_findings(report)
    # "verified" alone read as "the capsules are sealed": the flag is "at least one",
    # and an unsealed capsule is not a finding. Say how many (a fresh scan always
    # sets the count).
    console.print(
        f"  Seals    : {escape(report.sealed_capsule_count or 0)} of "
        f"{escape(report.capsule_count)} capsules "
        "carry a seal that verifies and covers their evidence (signer self-asserted)"
    )
    console.print()


def _print_coverage_table(report: AuditReport) -> None:
    table = Table(show_header=True, header_style="bold")
    table.add_column("Control", style="cyan", no_wrap=True)
    table.add_column("Title")
    table.add_column("Status", justify="center")
    table.add_column("Score", justify="right")
    table.add_column("Capsules", justify="right")

    for cov in report.coverages:
        colour = _status_colour(cov.status)
        table.add_row(
            safe(cov.control_id),  # a custom profile's own text, not markup
            safe(cov.control_title),
            f"[{colour}]{cov.status}[/{colour}]",
            "—" if cov.status == "not_applicable" else f"{cov.coverage_score * 100:.0f}%",
            str(len(cov.capsule_ids)),
        )
    console.print(table)
    console.print(f"[dim]{safe(COVERED_MEANING)}[/dim]", soft_wrap=True)
    if any(cov.evidence_not_captured for cov in report.coverages):
        console.print(
            "[dim]Not captured by this version: tool-permission-events.jsonl has no "
            "producer, so tool-permission / policy-event evidence is reported as not "
            "captured (not_applicable), never as missing.[/dim]"
        )


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@app.command("map")
def audit_map(
    data_dir: _DataDirArg = None,
    profile: _ProfileArg = "nist-ai-rmf",
    capsule_id: Annotated[
        Optional[str],
        typer.Option("--capsule", help="Audit a single capsule by ID"),
    ] = None,
    output_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON instead of a table"),
    ] = False,
    require_seal: _RequireSealArg = False,
) -> None:
    """Map capsule evidence to regulatory controls and report coverage gaps.

    Built-in profiles: nist-ai-rmf, eu-ai-act-high-risk, gdpr, soc2-type2, iso42001,
    scientific-reproducibility.
    "covered" means a supporting record exists, not that the obligation is met.
    Controls about accuracy, evaluation or improvement need a score or eval result
    in a capsule to be covered, and do not count failed model calls; controls about
    erasure, minimisation or accuracy of personal data are at most partial.

    Exits 1 if any required control has no evidence, or if a scanned capsule
    carries a .seal that fails verification (a ``seal_invalid`` finding: edited
    after sealing or a damaged seal). A capsule with no .seal is an
    ``integrity_not_established`` notice; its files are scored unless sealing is
    configured or --require-seal is given. A seal
    that verifies but does not name the capsule's evidence streams is a ``seal_unbound``
    notice and does not change the exit code. A capsule whose capture stopped part
    way is not scored; a ``capture_incomplete`` notice names it and the controls it
    holds evidence for.

    Scope: all capsules (default: where `nova capture` writes; or
    <data-dir>/capsules), or a single capsule with --capsule.

    \b
    Examples:
      # Audit a capsule against the EU AI Act profile
      nova audit map --profile eu-ai-act-high-risk --capsule <capsule-id>

      # Audit the capsules under another data root (reads <root>/capsules/)
      nova audit map --profile nist-ai-rmf --data-dir /srv/novafabric

      # Export the audit report as JSON
      nova audit map --profile gdpr --json
    """
    engine = _load_engine(data_dir, profile, capsule_id, require_seal=require_seal)
    report = engine.scan()

    if output_json:
        typer.echo(
            report.model_dump_json(
                indent=2, by_alias=True, exclude_none=True
            )
        )
    else:
        _print_report_summary(report)
        _print_coverage_table(report)
    # Review cli-a-03: the help has always promised this exit; nothing raised it.
    if not report.map_gate_passed:
        raise typer.Exit(code=1)
    # Exit 0 as for a pass, but nothing was checked. The JSON says it in its counts.
    if report.nothing_scored and not output_json:
        console.print(
            "[yellow]Nothing was scored[/yellow]: no control could be scored, "
            "so the gate was not applied.",
            soft_wrap=True,
        )


@app.command("report")
def audit_report(
    data_dir: _DataDirArg = None,
    profile: _ProfileArg = "nist-ai-rmf",
    output: Annotated[
        Optional[Path],
        typer.Option("--output", "-o", help="Write report to file (default: stdout)"),
    ] = None,
    format: Annotated[
        str,
        typer.Option(
            "--format",
            help="Output format: json-ld (default), json or text",
        ),
    ] = "json-ld",
    require_seal: _RequireSealArg = False,
) -> None:
    """Generate a full compliance audit report (JSON-LD or text).

    Scope: all capsules (default: where `nova capture` writes; or
    <data-dir>/capsules).

    \b
    Examples:
      nova audit report --profile eu-ai-act-high-risk

      # Write to a file
      nova audit report --profile gdpr --output report.json

      # Plain text output
      nova audit report --format text
    """
    require_choice(format, "--format", ("json-ld", "json", "text"))
    engine = _load_engine(data_dir, profile, require_seal=require_seal)
    report = engine.scan()

    if format == "text":
        lines: list[str] = [
            f"Audit Report: {report.report_id}",
            f"Generated: {report.generated_at.isoformat()}",
            f"Profile: {report.profile_name} ({report.framework})",
            f"Data dir: {report.data_dir}",
            f"Capsules scanned: {report.capsule_count}",
            f"Overall score: {report.overall_score * 100:.1f}%",
            f"Controls: {report.total_controls} total, "
            f"{report.covered_controls} covered, "
            f"{report.partial_controls} partial, "
            f"{report.missing_controls} missing, "
            f"{report.not_captured_controls} not captured by this version",
            f"Meaning: {COVERED_MEANING}",
            "",
        ]
        for finding in report.findings:
            label = "FINDING" if finding.blocking else "NOTICE"
            lines.append(f"{label} {finding.code}: capsule {finding.capsule_id}: {finding.message}")
        if report.findings:
            lines.append("")
        for cov in report.coverages:
            lines.append(
                f"[{cov.status.upper():12s}] {cov.control_id}  {cov.control_title}"
            )
            if cov.evidence_missing:
                for m in cov.evidence_missing:
                    lines.append(f"  MISSING: {m}")
            for m in cov.evidence_not_captured:
                lines.append(f"  NOT CAPTURED: {m}")
            for m in cov.evidence_integrity_not_established:
                lines.append(f"  INTEGRITY NOT ESTABLISHED: {m}")
        # Capsule folder names and profile text: no control codes to the terminal.
        content = printable("\n".join(lines))
    else:
        content = report.model_dump_json(indent=2, by_alias=True, exclude_none=True)

    if output is not None:
        output.write_text(content, encoding="utf-8")
        console.print(f"[green]ok[/green] Report written to {escape(output)}")
    else:
        typer.echo(content)


@app.command("verify")
def audit_verify(
    report_path: Annotated[
        Path,
        typer.Argument(help="Path to an audit report JSON-LD file"),
    ],
) -> None:
    """Check that an audit report is well-formed, and say what that does not prove.

    The report is **not signed**, so this is a schema check: it parses and has
    the report's shape. Its score, coverage and seal flag are what the report
    claims, not something this command re-derived — run ``nova audit map``
    against the capsules to recompute them (review cli-a-03).

    Scope: single audit report file.

    \b
    Examples:
      nova audit verify path/to/audit-report.json
    """
    if not report_path.exists():
        console.print(f"[red]x[/red] Report file not found: {safe(report_path)}")
        raise typer.Exit(code=1)

    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
        report = AuditReport.model_validate(data)
    except Exception as exc:
        console.print(f"[red]x[/red] Failed to parse audit report: {safe(exc)}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]ok[/green] Report {escape(report.report_id)} is well-formed "
        "(schema check only — the report is not signed)."
    )
    console.print(
        f"  Profile  : {escape(report.profile_name)}  ({escape(report.framework)})"
    )
    console.print(f"  Generated: {escape(report.generated_at.isoformat())}")
    console.print(
        f"  Score    : {report.overall_score * 100:.1f}%  "
        f"({escape(report.covered_controls)}/{escape(report.total_controls)} controls covered)"
    )
    console.print(f"  Meaning  : {safe(COVERED_MEANING)}", soft_wrap=True)
    if report.sealed_capsule_count is not None:
        seal_claim = (
            f"{report.sealed_capsule_count} of {report.capsule_count} capsules with a seal "
            "that verifies and covers their evidence"
        )
    elif report.evidence_seal_verified:
        seal_claim = "at least one capsule with a seal that verified"
    else:
        seal_claim = "no capsule with a seal that verified"
    console.print(
        f"  Seals    : {escape(seal_claim)} — claimed by the report, not re-checked here; "
        "nova audit map recomputes it"
    )


@app.command("bundle")
def audit_bundle(
    ctx: typer.Context,
    data_dir: _DataDirArg = None,
    profile: _ProfileArg = "nist-ai-rmf",
    output: Annotated[
        Path,
        typer.Option("--output", "-o", help="Output ZIP path"),
    ] = Path("audit-bundle.zip"),
    require_seal: _RequireSealArg = False,
    allow_unsafe_skips: Annotated[
        bool,
        typer.Option(
            "--allow-unsafe-skips",
            help=(
                "Include capsules whose redaction-proof.json records unsafe_skips or "
                "is not usable (as nova export-blob)."
            ),
        ),
    ] = False,
) -> None:
    """Export audit evidence as a ZIP archive for a compliance profile.

    Includes the audit report and all contributing capsule evidence files.
    A contributing capsule holding a symbolic link refuses the bundle (exit 1,
    nothing written), and so does one whose redaction-proof.json is missing,
    unusable or records unsafe_skips, unless --allow-unsafe-skips.

    Scope: all capsules (default: where `nova capture` writes; or
    <data-dir>/capsules).

    \b
    Examples:
      nova audit bundle --profile eu-ai-act-high-risk
      nova audit bundle --profile nist-ai-rmf --output nist-evidence.zip
    """
    engine = _load_engine(data_dir, profile, require_seal=require_seal)
    report = engine.scan()

    from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415
    from novafabric.compliance.audit.bundle import (  # noqa: PLC0415
        collect_evidence,
        contributing_capsules,
    )
    from novafabric.compliance.export._redaction_gate import (  # noqa: PLC0415
        UnsafeSkipsExportError,
    )

    contributing_ids = contributing_capsules(report)
    try:
        evidence = collect_evidence(
            engine.capsules_dir, report, allow_unsafe_skips=allow_unsafe_skips
        )
    except (CapsuleEntryError, UnsafeSkipsExportError) as exc:
        console.print(f"[red]Error:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc

    # The default name may hold a link someone else left: it is not written through.
    source = ctx.get_parameter_source("output")
    chosen = source is None or source.name != "DEFAULT"
    with (
        publishing_file(output, chosen=chosen, parents=False) as out,
        zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf,
    ):
        # Write the audit report as audit-report.json at the root
        report_json = report.model_dump_json(indent=2, by_alias=True, exclude_none=True)
        zf.writestr("audit-report.json", report_json)
        for arc_name, data in evidence:
            zf.writestr(arc_name, data)
    files_added = len(evidence)

    console.print(
        f"[green]ok[/green] Audit bundle written to [cyan]{escape(output)}[/cyan]  "
        f"({escape(files_added)} evidence files, {len(contributing_ids)} capsules)"
    )
    console.print(
        f"     Score: {report.overall_score * 100:.1f}%  "
        f"({escape(report.covered_controls)}/{escape(report.total_controls)} controls covered)"
    )
    console.print(f"     {safe(COVERED_MEANING)}", soft_wrap=True)


@app.command("coverage")
def audit_coverage(
    data_dir: _DataDirArg = None,
    profile: _ProfileArg = "nist-ai-rmf",
    threshold: Annotated[
        float,
        typer.Option(
            "--threshold",
            help="Minimum required coverage score (0.0–1.0). Exit 1 if below.",
            min=0.0,
            max=1.0,
        ),
    ] = 0.8,
    require_seal: _RequireSealArg = False,
) -> None:
    """Show regulatory control coverage for a data directory (CI gate).

    With sealing configured, or with --require-seal, only files that a capsule's
    verifying seal covers are scored. Files of an unsealed capsule are reported as
    integrity not established. A file under a broken seal is never scored.

    Exits 1 if the coverage score is below the threshold, or if a scanned capsule
    carries a .seal that fails verification (a ``seal_invalid`` finding). A
    ``seal_unbound`` notice (a valid seal that does not bind the evidence streams)
    never changes the exit code. Use in CI pipelines to gate promotion on compliance
    coverage.

    Scope: all capsules (default: where `nova capture` writes; or
    <data-dir>/capsules).

    \b
    Examples:
      nova audit coverage
      nova audit coverage --profile eu-ai-act-high-risk --threshold 0.9
    """
    engine = _load_engine(data_dir, profile, require_seal=require_seal)
    report = engine.scan()

    score_pct = report.overall_score * 100
    threshold_pct = threshold * 100
    colour = "green" if report.overall_score >= threshold else "red"

    console.print(
        f"[{escape(colour)}]{score_pct:.1f}%[/{escape(colour)}]  coverage  "
        f"(threshold: {threshold_pct:.1f}%  |  "
        f"profile: {escape(report.profile_name)})"
    )
    console.print(
        f"  {escape(report.covered_controls)} covered  "
        f"{escape(report.partial_controls)} partial  "
        f"{escape(report.missing_controls)} missing  "
        f"/ {escape(report.total_controls)} total controls"
    )
    console.print(f"  {safe(COVERED_MEANING)}", soft_wrap=True)

    _print_findings(report)

    if report.overall_score < threshold:
        console.print(
            f"[red]FAIL[/red] Coverage {score_pct:.1f}% is below threshold {threshold_pct:.1f}%"
        )
        # Print missing controls for CI diagnosis
        missing = [c for c in report.coverages if c.status in ("missing", "partial")]
        if missing:
            console.print("[dim]Controls needing evidence:[/dim]")
            for cov in missing:
                colour = _status_colour(cov.status)
                console.print(
                    f"  [{escape(colour)}]{escape(format(cov.status, '8s'))}[/{escape(colour)}] "
                    f"{escape(cov.control_id)}  {escape(cov.control_title)}"
                )
        raise typer.Exit(code=1)

    if report.blocking_findings:
        console.print(
            "[red]FAIL[/red] Coverage meets the threshold, but a capsule's seal failed "
            "verification (see the finding above)"
        )
        raise typer.Exit(code=1)

    console.print("[green]PASS[/green] Coverage meets threshold.")
