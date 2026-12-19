"""nova eval suite-chain verify — suite → task → scorer chain (ADR-0154 D4 / NF-230, experimental).

Read-only. Walks a suite-provenance document; with ``--root`` re-hashes every task and scorer
artifact it names; with ``--capsule`` walks each score in the capsule's ``scores.jsonl`` to its
scorer and task. Nothing is run and nothing is written.

Exit codes: 0 — intact (every link checked, none broken); 1 — broken (a missing, altered or
refused task or scorer, or a score that does not reach its scorer and task); 2 — input error
(the document, ``--root``, ``--capsule`` or ``scores.jsonl`` cannot be read or is invalid);
3 — incomplete (nothing broken, but a digest was not re-hashed or no score was walked).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, NoReturn, Optional

import typer

suite_chain_app = typer.Typer(
    help=(
        "Suite -> task -> scorer provenance chain (ADR-0154 NF-230, experimental). "
        "Verify only; runs nothing."
    ),
    no_args_is_help=True,
)

_EXIT = {"intact": 0, "broken": 1, "incomplete": 3}


def _input_error(message: str) -> NoReturn:
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(2)


@suite_chain_app.command("verify")
def suite_chain_verify_cmd(
    document: Annotated[
        Path,
        typer.Argument(help="Suite-provenance JSON document (suite, tasks, scorers)."),
    ],
    root: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option(
            "--root",
            help="Directory the document's task and scorer refs are relative to. "
            "Each is re-hashed; links and special files are refused.",
        ),
    ] = None,
    capsule: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option(
            "--capsule",
            help="Run capsule directory whose scores.jsonl is walked to the suite's scorers.",
        ),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", help="Emit the report as JSON.")] = False,
) -> None:
    """Walk suite -> tasks -> scorers; flag a missing or altered scorer or task.

    Exit 0 intact, 1 broken, 2 input error, 3 incomplete: without --root the
    digests are not re-hashed and without --capsule no score is walked, so
    the chain can be at best incomplete. Evidence only; it certifies nothing.

    \b
    Examples:
      nova eval suite-chain verify suite.json --root suite/ --capsule runs/01HX.../
      nova eval suite-chain verify suite.json --root suite/ --json
    """
    from novafabric.eval.integrity.suite_chain import (
        SuiteChainDocumentError,
        load_suite_provenance,
        verify_suite_chain,
    )
    from novafabric.eval.score_store import capsule_scores
    from novafabric.eval.scores import SCORES_FILENAME

    try:
        provenance = load_suite_provenance(document)
    except SuiteChainDocumentError as exc:
        _input_error(str(exc))
    if root is not None and not root.is_dir():
        _input_error(f"artifact root is not a directory: {root}")
    scores = None
    if capsule is not None:
        if not capsule.is_dir():
            _input_error(f"capsule directory not found: {capsule}")
        try:
            scores = capsule_scores(capsule)
        except (ValueError, OSError) as exc:
            _input_error(f"could not read {SCORES_FILENAME}: {exc}")

    report = verify_suite_chain(provenance, root=root, scores=scores)

    if json_out:
        typer.echo(json.dumps(report.model_dump(mode="json"), indent=2))
        raise typer.Exit(_EXIT[report.verdict.value])

    typer.echo(f"Suite {report.suite_id} {report.suite_version}: {report.verdict.value}")
    typer.echo(
        f"  tasks={report.tasks} scorers={report.scorers} "
        f"digests re-hashed={report.digests_rehashed} scores walked={report.scores_walked}"
    )
    typer.echo(f"  provenance digest: {report.provenance_digest}")
    for finding in report.findings:
        typer.echo(f"  BROKEN {finding.kind.value}: {finding.detail}")
    for item in report.unchecked:
        typer.echo(f"  unchecked: {item}")
    for note in report.notes:
        typer.echo(f"  note: {note}")
    typer.echo(report.honesty_line)
    raise typer.Exit(_EXIT[report.verdict.value])
