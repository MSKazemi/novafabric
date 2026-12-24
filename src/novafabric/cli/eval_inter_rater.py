"""nova eval inter-rater — human inter-rater agreement (ADR-0154 D4 / NF-224, experimental).

Read-only. Reads the capsule's ``scores.jsonl``, keeps the ``source: human`` records, and reports
Krippendorff's alpha per criterion with the ADR-0154 reliability tier. Raters appear only as
``sha256:`` digests. Nothing is written to the capsule.

Exit codes: 0 — report produced (a criterion whose agreement cannot be measured is reported with
``value: null`` and a reason); 2 — the capsule directory is missing, ``scores.jsonl`` cannot be
read, or ``--name`` matches no human-scored criterion.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from novafabric.cli._capsule_check import require_readable_capsule


def _format(report_value: float | None) -> str:
    return "n/a" if report_value is None else f"{report_value:.3f}"


def eval_inter_rater_cmd(
    capsule: Annotated[
        Path,
        typer.Option(
            "--capsule",
            help="Run capsule directory whose scores.jsonl holds the human scores.",
        ),
    ],
    name: Annotated[
        str | None,
        typer.Option("--name", help="Report only this score criterion (Score.name)."),
    ] = None,
    json_out: Annotated[
        bool,
        typer.Option("--json", help="Emit the report as JSON."),
    ] = False,
) -> None:
    """Report how far the human raters of each score criterion agree.

    Krippendorff's alpha over the capsule's human scores: nominal for boolean
    and categorical scores, interval for numeric ones. Tiers: >= 0.80
    reliable, 0.67 to under 0.80 tentative, below 0.67 unreliable. No value
    is given when fewer than two raters scored any item or all ratings are
    identical. Report only; nothing is written to the capsule.

    \b
    Examples:
      nova eval inter-rater --capsule runs/01HX.../
      nova eval inter-rater --capsule runs/01HX.../ --name helpfulness --json
    """
    from novafabric.eval.integrity.inter_rater import build_inter_rater_report
    from novafabric.eval.score_store import capsule_scores
    from novafabric.eval.scores import SCORES_FILENAME, imported_human_note

    if not capsule.is_dir():
        typer.echo(f"Error: capsule directory not found: {capsule}", err=True)
        raise typer.Exit(2)
    # A bare directory has its own answer here ("No human scores").
    require_readable_capsule(capsule, "nova eval inter-rater", code=2, manifest_optional=True)
    try:
        scores = capsule_scores(capsule)
    except (ValueError, OSError) as exc:
        typer.echo(f"Error: could not read {SCORES_FILENAME}: {exc}", err=True)
        raise typer.Exit(2) from exc

    report = build_inter_rater_report(scores, name=name)
    if name is not None and not report.criteria:
        typer.echo(f"Error: no human scores for criterion {name!r}", err=True)
        raise typer.Exit(2)

    if json_out:
        typer.echo(json.dumps(report.model_dump(mode="json"), indent=2))
        return

    typer.echo(
        f"Human scores: {report.human_scores} "
        f"(other sources ignored: {report.other_scores_ignored}, "
        f"superseded: {report.superseded_ignored})"
    )
    if report.imported_human_scores:
        typer.echo(imported_human_note(report.imported_human_scores))
    if not report.criteria:
        typer.echo("No human scores in this capsule.")
    for item in report.criteria:
        tier = item.reliability_tier.value if item.reliability_tier else "n/a"
        metric = item.metric or "n/a"
        typer.echo(
            f"{item.name}: alpha={_format(item.value)} tier={tier} metric={metric} "
            f"raters={item.rater_count} items={item.n_items} "
            f"single-rated={item.single_rated_items}"
        )
        if item.duplicate_ratings_ignored:
            typer.echo(
                f"  {item.duplicate_ratings_ignored} repeated rating(s) by the same "
                "rater ignored (the last one counts)"
            )
        if item.reason:
            typer.echo(f"  {item.reason}")
    typer.echo(report.honesty_line)
