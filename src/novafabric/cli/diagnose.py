# src/novafabric/cli/diagnose.py
from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric._capsule_incomplete import incomplete_capsule_kind
from novafabric._paths import default_capsule_dir
from novafabric._safe_path import is_safe_path_segment
from novafabric.cli._capsule_ref import UnfinishedCapsuleRefError, capsule_path_field
from novafabric.cli._markup import safe as escape
from novafabric.cli._output import emit_json
from novafabric.cli._path_arg import require_local_path
from novafabric.diagnose import CapsuleNotFoundError, attribute_failure
from novafabric.diagnose.verify import HypothesisVerification, RootCauseSearch

console = Console(emoji=False)


_VERDICT_STYLES = {
    "CONFIRMED": "green",
    "REFUTED": "red",
    "INCONCLUSIVE": "yellow",
}


class DiagnoseOutputFormat(str, Enum):
    text = "text"
    json = "json"


def diagnose_cmd(
    run_id: Annotated[
        str, typer.Argument(help="Run id of the failed capsule to diagnose.")
    ],
    capsule_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--capsule-dir",
            help="Capsule storage directory (defaults to $NOVAFABRIC_CAPSULE_DIR).",
        ),
    ] = None,
    output: Annotated[
        DiagnoseOutputFormat,
        typer.Option("--output", "-o", help="Output format."),
    ] = DiagnoseOutputFormat.text,
    intervene: Annotated[
        bool,
        typer.Option(
            "--intervene",
            help=(
                "Experimental (ADR-0101): verify the top hypothesis with a "
                "counterfactual intervention replay (ADR-0086) and record an "
                "evidence-based CONFIRMED / REFUTED / INCONCLUSIVE verdict."
            ),
        ),
    ] = False,
    reply: Annotated[
        Optional[str],
        typer.Option(
            "--reply",
            help=(
                "Experimental: the text the implicated model call should have "
                "returned. Only with --intervene. Without it or --reply-from, a "
                "call recorded as failed cannot get a verdict."
            ),
        ),
    ] = None,
    reply_from: Annotated[
        Optional[str],
        typer.Option(
            "--reply-from",
            metavar="RUN_ID[:INDEX]",
            help=(
                "Experimental: take the reply from a successful model call "
                "recorded in this capsule directory. INDEX counts model calls "
                "from 0. Only with --intervene."
            ),
        ),
    ] = None,
    replay_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--replay-dir",
            help=(
                "Base directory for the intervention replay output "
                "(default: $NOVAFABRIC_HOME/replays). Only with --intervene or "
                "--search-root-cause."
            ),
        ),
    ] = None,
    search_root_cause_flag: Annotated[
        bool,
        typer.Option(
            "--search-root-cause",
            help=(
                "Experimental (ADR-0101 NF-018): search for the earliest step "
                "whose correction flips the outcome (failure -> success). Sweeps "
                "the NF-019 causal-root candidates with a bounded number of "
                "intervention replays until one confirms; every attempt is "
                "recorded, so the search itself is auditable. Each replay runs "
                "your command: tools run live and can spend tokens."
            ),
        ),
    ] = False,
    max_interventions: Annotated[
        int,
        typer.Option(
            "--max-interventions",
            min=1,
            help=(
                "Bound on how many causal-root candidates --search-root-cause "
                "will test (default: 8, hard ceiling: 50). Only with "
                "--search-root-cause."
            ),
        ),
    ] = 8,
) -> None:
    """Attribute a failed run to its most likely responsible step (ADR-0084).

    Walks the captured trace plus the lineage / causal graph and produces a
    ranked attribution: which agent/step is most likely responsible, plus an
    AgentErrorTaxonomy label (MEMORY / REFLECTION / PLANNING / ACTION / SYSTEM /
    UNKNOWN). Scores are relative ranking weights, not probabilities.

    With --intervene (experimental, ADR-0101 NF-017) the top hypothesis is
    additionally tested: an InterventionSpec is auto-synthesized, the capsule is
    replayed counterfactually (ADR-0086), and the verdict records whether the
    intervention flipped the outcome — evidence-based, never guessed. The replay
    answers model calls on the supported SDK surfaces from the recorded run;
    tools and calls on any other surface run live, so it can spend tokens and
    cause side effects.

    With --search-root-cause (experimental, ADR-0101 NF-018) the search widens:
    the NF-019 causal-root candidates are swept, earliest/shallowest-ranked
    first, with a bounded number of intervention replays, until one
    confirms an outcome flip — the decisive root cause, replay-proven rather
    than merely ranked.

    Scope: single failed run capsule.

    \b
    Examples:
      # Diagnose a failed run in the default capsule directory
      nova diagnose run-2026-06-11-abc123

      # Diagnose a capsule stored elsewhere, as JSON
      nova diagnose run-xyz --capsule-dir ./capsules --output json

      # Verify the top hypothesis with a counterfactual replay (experimental)
      nova diagnose run-xyz --intervene

      # Give the failed call a reply, typed or taken from a successful run
      nova diagnose run-xyz --intervene --reply "OK"
      nova diagnose run-xyz --intervene --reply-from run-abc:0

      # Search for the decisive root cause across ranked candidates (experimental)
      nova diagnose run-xyz --search-root-cause --max-interventions 5
    """
    require_local_path(capsule_dir, "--capsule-dir")
    if replay_dir is not None and not (intervene or search_root_cause_flag):
        console.print(
            "[red]--replay-dir only applies with --intervene or "
            "--search-root-cause[/red]"
        )
        raise typer.Exit(code=1)
    if (reply is not None or reply_from is not None) and not intervene:
        console.print("[red]--reply and --reply-from only apply with --intervene[/red]")
        raise typer.Exit(code=1)
    if reply is not None and reply_from is not None:
        console.print("[red]Give --reply or --reply-from, not both[/red]")
        raise typer.Exit(code=1)
    if max_interventions != 8 and not search_root_cause_flag:
        console.print(
            "[red]--max-interventions only applies with --search-root-cause[/red]"
        )
        raise typer.Exit(code=1)

    base = (capsule_dir or default_capsule_dir()).resolve()
    if not is_safe_path_segment(run_id):  # joined to the store, "./<id>" is its capsule <id>
        console.print(f"[red]Not a run id: '{escape(run_id)}' (a path is not looked up)[/red]")
        raise typer.Exit(code=1)
    cap = base / run_id

    # Best-effort lineage store for the causal-depth bias; absent/empty is fine.
    lineage_store = None
    try:
        from novafabric.lineage._store import LineageStore

        lineage_store = LineageStore(read=True)
    except Exception:
        lineage_store = None

    try:
        result = attribute_failure(cap, lineage_store=lineage_store)
    except CapsuleNotFoundError:
        if incomplete_capsule_kind(cap) == "no-manifest":
            unfinished = UnfinishedCapsuleRefError(run_id, cap)
            console.print(str(unfinished), style="red", markup=False, soft_wrap=True)
            raise typer.Exit(code=1) from None
        console.print(
            f"[red]No capsule found for run id '{escape(run_id)}' under {escape(base)}[/red]"
        )
        raise typer.Exit(code=1)

    verification: HypothesisVerification | None = None
    if intervene:
        from novafabric.diagnose.verify import (
            ReplyUnavailableError,
            recorded_reply,
            user_reply,
            verify_hypothesis,
        )

        supplied = None
        if reply is not None:
            supplied = user_reply(reply)
        elif reply_from is not None:
            try:
                supplied = recorded_reply(base, reply_from)
            except ReplyUnavailableError as exc:
                console.print(f"[red]--reply-from: {escape(exc)}[/red]")
                raise typer.Exit(code=1)
        elif output is DiagnoseOutputFormat.text:
            # Said before the replay, which runs the command. JSON output carries
            # the same in ``reason`` and ``reply_source``.
            console.print(
                "[yellow]No reply supplied: if the implicated call was recorded as "
                "failed, no verdict is possible (see --reply / --reply-from).[/yellow]"
            )

        verification = verify_hypothesis(
            cap, result, replays_base_dir=replay_dir, reply=supplied
        )

    root_cause: RootCauseSearch | None = None
    if search_root_cause_flag:
        from novafabric.diagnose.verify import search_root_cause

        root_cause = search_root_cause(
            cap, replays_base_dir=replay_dir, max_interventions=max_interventions
        )

    if output is DiagnoseOutputFormat.json:
        payload = {**result.as_dict(), **capsule_path_field(cap)}
        if verification is not None:
            payload["verification"] = verification.as_dict()
        if root_cause is not None:
            payload["root_cause_search"] = root_cause.as_dict()
        emit_json(json.dumps(payload))
        return

    head = f"[bold]Failure attribution for[/bold] {escape(result.run_id)} " \
        f"([yellow]{escape(result.status)}[/yellow])"
    console.print(head)
    if result.responsible is None:
        console.print(
            f"[yellow]Taxonomy:[/yellow] {escape(result.taxonomy.value)} — {escape(result.note)}"
        )
        if verification is not None:
            _print_verification(verification)
        if root_cause is not None:
            _print_root_cause_search(root_cause)
        return

    console.print(
        f"[bold]Most likely responsible:[/bold] "
        f"[red]{escape(result.responsible.step_id)}[/red] "
        f"({escape(result.responsible.name)}) — "
        f"[magenta]{escape(result.taxonomy.value)}[/magenta]"
    )

    table = Table(title="Ranked step attribution")
    table.add_column("rank", justify="right")
    table.add_column("step_id")
    table.add_column("name")
    table.add_column("kind")
    table.add_column("score", justify="right")
    table.add_column("taxonomy")
    for i, step in enumerate(result.ranked):
        table.add_row(
            str(i),
            escape(step.step_id),
            escape(step.name),
            escape(step.kind),
            f"{step.score:.2f}",
            step.taxonomy.value,
        )
    console.print(table)
    console.print(f"[dim]{escape(result.note)}[/dim]")
    if verification is not None:
        _print_verification(verification)
    if root_cause is not None:
        _print_root_cause_search(root_cause)


def _print_verification(v: HypothesisVerification) -> None:
    """Human-readable NF-022 verdict block (ADR-0101, experimental)."""
    style = _VERDICT_STYLES.get(v.verdict.value, "yellow")
    console.print()
    console.print(
        "[bold]Hypothesis verification "
        "(counterfactual, ADR-0101 — experimental)[/bold]"
    )
    console.print(f"  Verdict: [{escape(style)}]{escape(v.verdict.value)}[/{escape(style)}]")
    if v.hypothesis is not None:
        console.print(
            f"  Hypothesis: {escape(v.hypothesis['step_id'])} "
            f"({escape(v.hypothesis['name'])}) — {escape(v.hypothesis['taxonomy'])}"
        )
    if v.intervention is not None:
        selector = v.intervention.get("selector", {})
        where = selector.get("event_index", selector.get("span_id"))
        console.print(
            f"  Intervention: {escape(v.intervention['substitution'])} "
            f"on {escape(v.intervention['stream'])}{escape(f'[{where}]')}"
        )
    else:
        console.print("  Intervention: none applied")
    source = v.reply_source
    if source is None:
        console.print("  Reply: none supplied")
    elif source["origin"] == "user":
        console.print("  Reply: supplied by the user")
    else:
        console.print(
            f"  Reply: recorded in run {escape(source['run_id'])}, "
            f"call {escape(source['call_index'])}"
        )
    original = escape(v.original_outcome.get("status"))
    if v.counterfactual_outcome is not None:
        cf = v.counterfactual_outcome
        exit_part = (
            f" (exit code {escape(cf['exit_code'])})"
            if cf.get("exit_code") is not None
            else ""
        )
        console.print(
            f"  Outcome: original={original} -> "
            f"counterfactual={escape(cf['status'])}{exit_part}"
        )
    else:
        console.print(f"  Outcome: original={original} -> counterfactual=not run")
    if v.intervened_capsule is not None:
        console.print(f"  Intervened capsule: {escape(v.intervened_capsule)}")
    console.print(f"  {escape(v.reason)}")
    console.print(f"  [dim]{escape(v.note)}[/dim]")


def _print_root_cause_search(search: RootCauseSearch) -> None:
    """Human-readable NF-018 counterfactual root-cause search block (ADR-0101)."""
    console.print()
    console.print(
        "[bold]Counterfactual root-cause search "
        "(ADR-0101 §NF-018 — experimental)[/bold]"
    )
    table = Table(title="Candidates tested (earliest/shallowest-ranked first)")
    table.add_column("step_id")
    table.add_column("name")
    table.add_column("kind")
    table.add_column("taxonomy")
    table.add_column("verdict")
    for attempt in search.attempts:
        style = _VERDICT_STYLES.get(attempt.verdict.value, "yellow")
        table.add_row(
            escape(attempt.step_id),
            escape(attempt.name),
            escape(attempt.kind),
            attempt.taxonomy.value,
            f"[{style}]{attempt.verdict.value}[/{style}]",
        )
    console.print(table)
    if search.confirmed is not None:
        console.print(
            "[green]Decisive root cause confirmed:[/green] "
            f"{escape(search.confirmed.hypothesis['step_id'])} "  # type: ignore[index]
            f"({escape(search.confirmed.hypothesis['name'])})"  # type: ignore[index]
        )
    else:
        console.print("[yellow]No candidate confirmed a decisive root cause.[/yellow]")
    console.print(f"  [dim]{escape(search.note)}[/dim]")
