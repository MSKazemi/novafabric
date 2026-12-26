"""``nova eval evidence-gate``: the report-only evidence-aware evaluation gate."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Optional

import typer

from novafabric._oneline import one_line
from novafabric.cli._path_arg import require_local_path

if TYPE_CHECKING:
    from novafabric.eval.evidence_gate import EvidenceGateReport

#: Findings that mean the two sides were never compared.
_NOT_EVALUATED = ("baseline_unavailable", "candidate_unavailable", "evaluation_error")


class Direction(str, Enum):
    HIGHER_BETTER = "higher-better"
    LOWER_BETTER = "lower-better"


def evidence_gate_cmd(
    baseline: Annotated[str, typer.Argument(help="Baseline experiment id or record path.")],
    candidate: Annotated[str, typer.Argument(help="Candidate experiment id or record path.")],
    metric: Annotated[str, typer.Option("--metric", help="Boolean metric to judge.")],
    direction: Annotated[
        Direction, typer.Option("--direction", help="Which way the metric is good.")
    ],
    p0: Annotated[float, typer.Option(help="Acceptable pass rate (threshold).")] = 0.9,
    p1: Annotated[float, typer.Option(help="Pass rate that counts as a regression.")] = 0.7,
    alpha: Annotated[float, typer.Option(help="False-positive budget.")] = 0.05,
    beta: Annotated[float, typer.Option(help="False-negative budget.")] = 0.05,
    experiments_dir: Annotated[
        Optional[Path], typer.Option("--experiments-dir", help="Experiment store.")
    ] = None,
    accept_unsigned_scores: Annotated[
        bool,
        typer.Option(
            "--accept-unsigned-scores",
            help="Count scores that no seal covers; without it they give UNKNOWN.",
        ),
    ] = False,
    accept_imported_scores: Annotated[
        bool,
        typer.Option(
            "--accept-imported-scores",
            help="Count scores imported from another tool; without it they give UNKNOWN.",
        ),
    ] = False,
    accept_imported_capsules: Annotated[
        bool,
        typer.Option(
            "--accept-imported-capsules",
            help="Count capsules NovaFabric did not capture; without it they give UNKNOWN.",
        ),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit the report as JSON.")] = False,
) -> None:
    """Report PASS_CANDIDATE, FAIL or UNKNOWN for a candidate (experimental, report-only).

    Report-only: it blocks nothing, writes nothing and exits 0 for every verdict it
    could work out. Read the verdict from the output. The candidate is judged against
    --p0 and --p1; its pass rate is not compared with the baseline's. Exit 2: a command
    line it cannot parse, or (after the report) a baseline or candidate that cannot be
    loaded or evaluated.
    """
    require_local_path(experiments_dir, "--experiments-dir")
    from novafabric.eval.evidence_gate import evaluate_evidence_gate

    report = evaluate_evidence_gate(
        baseline,
        candidate,
        metric=metric,
        direction=direction.value,
        experiments_dir=experiments_dir,
        p0=p0,
        p1=p1,
        alpha=alpha,
        beta=beta,
        accept_unsigned_scores=accept_unsigned_scores,
        accept_imported_scores=accept_imported_scores,
        accept_imported_capsules=accept_imported_capsules,
    )
    # A verdict on evidence is a result; no evidence at all is bad input.
    unusable = [f.detail for f in report.findings if f.code in _NOT_EVALUATED]
    if as_json:
        typer.echo(report.model_dump_json(indent=2))
    else:
        _print_report(report, accept_unsigned_scores)
        if accept_imported_scores:
            typer.echo(f"note: {report.imported_scores} imported score(s) were accepted")
        if accept_imported_capsules:
            typer.echo(f"note: {report.imported_capsules} imported capsule(s) were accepted")
    if unusable:
        typer.echo(one_line(f"error: could not evaluate: {'; '.join(unusable)}"), err=True)
        raise typer.Exit(code=2)


def _print_report(report: EvidenceGateReport, accept_unsigned_scores: bool) -> None:
    typer.echo(f"REPORT ONLY (nothing is blocked): {report.verdict.value}")
    typer.echo(one_line(f"metric: {report.metric} ({report.direction})"))
    for finding in report.findings:
        where = f" [{finding.evidence_ref}]" if finding.evidence_ref else ""
        typer.echo(one_line(f"  {finding.effect}: {finding.code}: {finding.detail}{where}"))
    if accept_unsigned_scores:
        typer.echo("note: unsigned scores were accepted")
