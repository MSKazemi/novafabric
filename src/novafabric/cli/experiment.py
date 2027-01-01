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

"""``nova experiment`` — dataset-experiment harness (experimental, ADR-0120).

Run a target command across every item of a pinned JSONL dataset (one Run
Capsule per item), record an immutable content-addressed ``Experiment``, and
compare two experiments through the existing ADR-0080 significance gate
(exit 3 on a regression). Fully local, offline,
zero-token.
"""

from __future__ import annotations

import json
from pathlib import Path
from statistics import fmean
from typing import TYPE_CHECKING, Annotated, NoReturn, Optional

import typer
from rich.console import Console
from rich.table import Column, Table

from novafabric.cli._markup import safe
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import (
    non_empty_path,
    require_directory,
    require_text,
    require_writable_directory,
    require_writable_file,
)
from novafabric.eval.experiment import TargetKind

if TYPE_CHECKING:
    from novafabric.eval.experiment import Experiment
    from novafabric.eval.experiment_compare import ExperimentComparison

console = Console(emoji=False)

experiment_app = typer.Typer(
    name="experiment",
    help="Dataset-experiment harness: run, list, show, compare (experimental, ADR-0120).",
    no_args_is_help=True,
)

_EXPERIMENTS_DIR_OPTION = typer.Option(
    "--experiments-dir",
    parser=non_empty_path,
    metavar="PATH",
    help="Experiment store (default: $NOVAFABRIC_EXPERIMENTS_DIR or ./.novafabric/experiments).",
)


def _fail(message: str, *, code: int = 2) -> NoReturn:
    # Escaped here: *message* quotes paths and refs, where "[/x]" is not markup.
    console.print(f"[red]Experiment error:[/red] {escape(message)}")
    raise typer.Exit(code=code)


def _print_summary(experiment: Experiment) -> None:
    from novafabric.eval.experiment import count_items

    ok = sum(1 for r in experiment.runs if r.status.value == "ok")
    console.print(
        f"[green]✓[/green] Experiment [bold]{escape(experiment.experiment_id)}[/bold] finalized"
    )
    console.print(
        f"  dataset: {safe(experiment.dataset_ref.name)}@{safe(experiment.dataset_ref.version)} "
        f"({escape(experiment.dataset_ref.dataset_hash[:19])}…)"
    )
    console.print(f"  items: {escape(ok)}/{len(experiment.runs)} ok")
    not_scored = sum(1 for r in experiment.runs if r.not_scored is not None)
    if not_scored:
        console.print(
            f"  not scored: {not_scored} (a masker changed the output; "
            "neither pass nor fail)",
            style="yellow",
            markup=False,
        )
    if experiment.score_config_digest is not None:
        console.print(
            f"  score config: {escape(experiment.score_config_ref)} "
            f"({escape(experiment.score_config_digest)})"
        )
    for agg in experiment.aggregate:
        band = ""
        if agg.wilson is not None:
            band = f"  wilson=[{agg.wilson[0]:.3f}, {agg.wilson[1]:.3f}]"
        console.print(
            f"  {safe(agg.metric)}: {escape(agg.reducer)}={agg.value:.3f}  "
            f"n={escape(agg.n)}{escape(band)}"
        )
    counts = count_items(experiment.runs)  # from the runs, so older records show them too
    console.print(
        f"  attempted: {safe(counts.attempted)}  errored: {safe(counts.errored)}  "
        f"not evaluated: {safe(counts.not_evaluated)}  scored: {safe(counts.scored)}"
    )


def _print_numeric_comparison(comparison: ExperimentComparison) -> None:
    """Mean and drift of a numeric metric.

    The SPRT reads pass/fail outcomes, so for a numeric metric it saw none and its
    ``continue`` says nothing about the values.
    """
    pairs = [
        (item.baseline, item.candidate)
        for item in comparison.per_item
        if item.baseline is not None and item.candidate is not None
    ]
    base_mean = fmean(base for base, _ in pairs)
    cand_mean = fmean(cand for _, cand in pairs)
    console.print(
        f"mean: {base_mean:.4g} -> {cand_mean:.4g}  "
        f"(shift {cand_mean - base_mean:+.4g}, {len(pairs)} paired item(s))"
    )
    drift = comparison.significance.get("drift")
    if drift is None:
        console.print("drift: [yellow]not tested[/yellow] (needs at least 2 paired items)")
    else:
        low, high = drift["ci"]
        console.print(
            f"drift: {'[yellow]detected[/yellow]' if drift['detected'] else 'not detected'}  "
            f"(95% CI of the shift: {low:+.4g} to {high:+.4g})"
        )
    console.print(
        "SPRT verdict: not applied (numeric metrics are not gated)  "
        f"(exit {int(comparison.exit_code)})"
    )


def _print_comparison(comparison: ExperimentComparison, as_json: bool) -> None:
    for note in comparison.score_caveats:  # stderr: --json output stays the record
        typer.echo(f"note: {note}", err=True)
    if as_json:
        typer.echo(comparison.model_dump_json(indent=2))
        return
    sprt = comparison.significance.get("sprt", {})
    changed = sum(1 for item in comparison.per_item if item.changed)
    unmatched = sum(
        1 for item in comparison.per_item if item.baseline is None or item.candidate is None
    )
    console.print(
        f"metric: {safe(comparison.metric)}  items: {len(comparison.per_item)} "
        f"(changed={escape(changed)}, unmatched={escape(unmatched)})"
    )
    if comparison.significance.get("candidate", {}).get("n"):
        color = "red" if comparison.is_regression() else "green"
        console.print(
            f"SPRT verdict: [{escape(color)}]{escape(sprt.get('verdict'))}[/{escape(color)}]  "
            f"llr={sprt.get('llr', 0.0):.2f}  (exit {escape(comparison.exit_code)})"
        )
    else:
        _print_numeric_comparison(comparison)
    lost = comparison.lost_item_ids()
    if lost:
        console.print(
            f"[red]regression:[/red] {len(lost)} item(s) scored in the baseline have no score "
            f"in the candidate (first: {escape(lost[0])})"
        )
    pin = comparison.score_config
    if pin is not None:
        style = {True: "green", False: "red", None: "yellow"}[pin.comparable]
        label = {True: "comparable", False: "NOT comparable", None: "not pinned"}[
            pin.comparable
        ]
        console.print(
            f"score config: [{escape(style)}]{escape(label)}[/{escape(style)}] — "
            f"{escape(pin.message)}"
        )


def _enforce_comparable(comparison: ExperimentComparison, require: bool) -> None:
    """With ``--require-comparable``, anything but a shared pinned digest exits 2."""
    pin = comparison.score_config
    if require and (pin is None or pin.comparable is not True):
        reason = "no score-config block" if pin is None else pin.message
        _fail(f"--require-comparable: {reason}")


@experiment_app.command(
    "run",
    context_settings={"allow_extra_args": True, "allow_interspersed_args": False},
)
def experiment_run_cmd(
    ctx: typer.Context,
    command: Annotated[
        list[str],
        typer.Argument(
            help="Command to run once per dataset item ({input}/{item_id}/{expected} "
            "placeholders are substituted)."
        ),
    ],
    dataset: Annotated[
        Path, typer.Option("--dataset", help="JSONL dataset file (one item per line).")
    ],
    target: Annotated[
        str, typer.Option("--target", help="Resolved target ref under test, e.g. my-agent@1.2.0.")
    ],
    target_kind: Annotated[
        TargetKind, typer.Option("--target-kind", help="Target kind.")
    ] = TargetKind.AGENT,
    target_label: Annotated[
        Optional[str],
        typer.Option("--target-label", help="Deployment label the ref was resolved through."),
    ] = None,
    metric: Annotated[
        str, typer.Option("--metric", help="Boolean metric name for the exact-match scorer.")
    ] = "exact_match",
    dataset_name: Annotated[
        Optional[str], typer.Option("--dataset-name", help="Dataset name (default: file stem).")
    ] = None,
    dataset_version: Annotated[
        Optional[str],
        typer.Option("--dataset-version", help="Dataset version label (default: content hash)."),
    ] = None,
    baseline: Annotated[
        Optional[str],
        typer.Option(
            "--baseline",
            help="Baseline experiment id/path: also compare and exit with the gate's code.",
        ),
    ] = None,
    runs_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--runs-dir",
            parser=non_empty_path,
            metavar="PATH",
            help="Base directory for the per-item Run Capsules.",
        ),
    ] = None,
    experiments_dir: Annotated[Optional[Path], _EXPERIMENTS_DIR_OPTION] = None,
    out: Annotated[
        Optional[Path],
        typer.Option("--out", "-o", help="Also write the finalized record to this path."),
    ] = None,
    timeout_s: Annotated[
        Optional[float],
        typer.Option("--timeout", min=0.001, help="Per-item timeout in seconds."),
    ] = None,
    score_config: Annotated[
        Optional[str],
        typer.Option(
            "--score-config",
            help="Pin the aggregate to a registered score config (ADR-0117 D4): "
            "NAME, NAME@VERSION or sha256:<hex>. Resolved read-only before any item "
            "runs; its digest is recorded. Unresolvable/mismatched => exit 2.",
        ),
    ] = None,
    require_comparable: Annotated[
        bool,
        typer.Option(
            "--require-comparable",
            help="With --baseline: exit 2 unless both experiments share the same "
            "pinned score-config digest.",
        ),
    ] = False,
) -> None:
    """Run a command across every dataset item; record an immutable Experiment.

    Exits 2 when no item was scored, and without ``--baseline`` also when any
    item errored; the record is stored either way.

    One Run Capsule per item (existing capture path); items with an ``expected``
    value get a zero-token boolean exact-match score. With ``--baseline`` the
    run is also compared against a stored experiment and the process exits with
    the gate code (3 = significant regression, or lost baseline-scored items).

    Scope: one dataset x one target; fully local and offline.

    \b
    Examples:
      nova experiment run --dataset items.jsonl --target my-agent@1.2.0 -- \\
          python agent.py --question "{input}"

      # CI gate against a stored baseline (exit 3 on a regression)
      nova experiment run --dataset items.jsonl --target my-agent@1.3.0 \\
          --baseline 01JZ… -- python agent.py "{input}"

      # Pin the aggregate to a registered score config (ADR-0117 D4)
      nova experiment run --dataset items.jsonl --target my-agent@1.3.0 \\
          --score-config exact_match@1 -- python agent.py "{input}"
    """
    from novafabric.capsule._manifest_write import (
        SealedCapsuleError,
        check_export_directory,
    )
    from novafabric.capture.orchestrator import CapsuleDirectoryError
    from novafabric.eval.experiment import (
        ExperimentError,
        ExperimentTarget,
        default_experiments_dir,
        load_experiment,
        save_experiment,
    )
    from novafabric.eval.experiment_compare import compare_experiments
    from novafabric.eval.experiment_dataset import DatasetError, load_dataset
    from novafabric.eval.experiment_runner import run_experiment
    from novafabric.eval.score_config_pin import ScoreConfigPinError
    from novafabric.masking import MaskerRegistrationError, MaskingConfigError

    full_command = list(command) + list(ctx.args)
    require_text(target, "--target")
    require_text(metric, "--metric")
    require_text(dataset_name, "--dataset-name")
    require_text(dataset_version, "--dataset-version")
    if target_label:
        require_text(target_label, "--target-label")
    try:
        loaded = load_dataset(dataset, name=dataset_name, version=dataset_version)
    except DatasetError as exc:
        _fail(str(exc))

    baseline_exp = None
    if baseline is not None:
        try:
            baseline_exp = load_experiment(baseline, experiments_dir)
        except ExperimentError as exc:
            _fail(str(exc))

    # Before the first item: both are written after the last one, so a mistake in them
    # used to lose the record of a whole run.
    require_writable_directory(
        experiments_dir if experiments_dir is not None else default_experiments_dir(),
        "--experiments-dir" if experiments_dir is not None else "NOVAFABRIC_EXPERIMENTS_DIR",
    )
    require_writable_file(out, "--out", source=dataset, creates_parents=True)
    # Also before the first item: save_experiment refuses a store inside a sealed capsule too,
    # but only after the target command has run once per dataset item.
    try:
        check_export_directory(
            experiments_dir if experiments_dir is not None else default_experiments_dir()
        )
    except SealedCapsuleError as exc:
        _fail(str(exc))

    refused: list[tuple[str, str]] = []
    try:
        experiment = run_experiment(
            loaded,
            full_command,
            target=ExperimentTarget(kind=target_kind, ref=target, label=target_label),
            metric=metric,
            runs_dir=runs_dir,
            score_config_ref=score_config,
            baseline_experiment_id=baseline_exp.experiment_id if baseline_exp else None,
            timeout_s=timeout_s,
            on_score_refused=lambda item_id, why: refused.append((item_id, why)),
        )
    except ScoreConfigPinError as exc:
        _fail(str(exc))
    except CapsuleDirectoryError as exc:
        _fail(str(exc))
    except (MaskingConfigError, MaskerRegistrationError) as exc:
        console.print(f"[red]Masking pipeline error (fail-closed):[/red] {escape(str(exc))}")
        raise typer.Exit(code=2) from exc
    try:
        path = save_experiment(experiment, experiments_dir)
    except SealedCapsuleError as exc:  # the store became a sealed capsule while the items ran
        _fail(str(exc))
    except ExperimentError as exc:
        _fail(str(exc))
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(experiment.model_dump(mode="json", exclude_none=True), indent=2) + "\n",
            encoding="utf-8",
        )
    _print_summary(experiment)
    console.print(f"  stored: {safe(path)}")
    if refused:  # after the result: only the score store entries are missing
        for item_id, why in refused:
            typer.echo(f"Experiment error: item {item_id}: score not stored: {why}", err=True)
        raise typer.Exit(code=2)

    counts = experiment.item_counts
    assert counts is not None  # run_experiment always records them
    if counts.scored == 0:
        _fail(
            f"no item was scored ({counts.errored} errored, {counts.not_evaluated} not "
            "evaluated, for example without an expected value), so nothing was evaluated"
        )
    # With a baseline, the comparison judges which lost items matter.
    if baseline_exp is None and counts.errored:
        _fail(f"{counts.errored} of {counts.attempted} item(s) errored, so this is not a pass")

    if baseline_exp is not None:
        try:
            comparison = compare_experiments(baseline_exp, experiment, metric=metric)
        except ExperimentError as exc:
            _fail(str(exc))
        _print_comparison(comparison, as_json=False)
        _enforce_comparable(comparison, require_comparable)
        if comparison.exit_code != 0:
            raise typer.Exit(code=comparison.exit_code)


@experiment_app.command("list")
def experiment_list_cmd(
    experiments_dir: Annotated[Optional[Path], _EXPERIMENTS_DIR_OPTION] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """List stored experiments (oldest first)."""
    from novafabric.eval.experiment import (
        ExperimentError,
        default_experiments_dir,
        experiment_record,
        list_experiments,
    )

    # A named store must exist; the default one is only created by the first run.
    require_directory(
        experiments_dir if experiments_dir is not None else default_experiments_dir(),
        "--experiments-dir" if experiments_dir is not None else "NOVAFABRIC_EXPERIMENTS_DIR",
        must_exist=experiments_dir is not None,
    )
    try:
        experiments = list_experiments(experiments_dir)
    except ExperimentError as exc:
        _fail(str(exc))
    if as_json:
        typer.echo(json.dumps([experiment_record(e) for e in experiments], indent=2))
        return
    if not experiments:
        console.print("No experiments recorded.")
        return
    # compare and show take the id, so a narrow terminal must not cut it.
    table = Table(
        Column("experiment_id", no_wrap=True),
        "dataset",
        "target",
        "items",
        Column("status", no_wrap=True),
        "created_at",
    )
    for e in experiments:
        table.add_row(
            e.experiment_id,
            escape(f"{e.dataset_ref.name}@{e.dataset_ref.version}"),
            escape(e.target.ref),
            str(len(e.runs)),
            e.status,
            escape(e.created_at),
        )
    console.print(table)


@experiment_app.command("show")
def experiment_show_cmd(
    experiment_id: Annotated[str, typer.Argument(help="Experiment id or record path.")],
    experiments_dir: Annotated[Optional[Path], _EXPERIMENTS_DIR_OPTION] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit the raw JSON record.")] = False,
) -> None:
    """Show one experiment record (per-item runs + aggregate)."""
    from novafabric.eval.experiment import (
        ExperimentError,
        experiment_record,
        load_experiment,
    )

    try:
        experiment = load_experiment(experiment_id, experiments_dir)
    except ExperimentError as exc:
        _fail(str(exc))
    if as_json:
        typer.echo(json.dumps(experiment_record(experiment), indent=2))
        return
    _print_summary(experiment)
    for run in experiment.runs:
        console.print(
            f"  {escape(run.item_id)}: {escape(run.status.value)}  "
            f"capsule={escape(run.capsule_ref)}"
        )
        if run.not_scored is not None:
            console.print(f"    not scored: {run.not_scored}", style="yellow", markup=False)


@experiment_app.command("compare")
def experiment_compare_cmd(
    baseline: Annotated[str, typer.Argument(help="Baseline experiment id or record path.")],
    candidate: Annotated[str, typer.Argument(help="Candidate experiment id or record path.")],
    metric: Annotated[
        str, typer.Option("--metric", help="Metric to compare.")
    ] = "exact_match",
    p0: Annotated[float, typer.Option(help="Acceptable pass-rate H0 (ADR-0080).")] = 0.9,
    p1: Annotated[float, typer.Option(help="Regression-threshold pass-rate H1.")] = 0.7,
    alpha: Annotated[float, typer.Option(help="False-positive budget.")] = 0.05,
    beta: Annotated[float, typer.Option(help="False-negative budget.")] = 0.05,
    experiments_dir: Annotated[Optional[Path], _EXPERIMENTS_DIR_OPTION] = None,
    out: Annotated[
        Optional[Path],
        typer.Option("--out", "-o", help="Write the comparison record to this path."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit the record as JSON.")] = False,
    require_comparable: Annotated[
        bool,
        typer.Option(
            "--require-comparable",
            help="Exit 2 unless both experiments pinned the same score-config digest "
            "(ADR-0117 D4); default reports comparability without gating on it.",
        ),
    ] = False,
) -> None:
    """Compare two experiments; exit 3 on a regression.

    Per-item alignment by ``item_id``; the verdict is produced verbatim by the
    existing ADR-0080 significance gate. Comparing experiments over different
    pinned datasets is a hard error, and so is a metric no item carries on both
    sides (exit 2 — no evidence is not "no regression"), or an item recorded as
    scored whose score is no longer in its capsule (exit 2). An item scored in
    the baseline but not in the candidate is a regression (exit 3). Otherwise
    only a boolean metric can exit 3, on a statistically significant SPRT
    verdict; a numeric one reports mean and drift.

    The result's ``score_config`` block reports whether both aggregates were
    computed under the same pinned score-config digest (true), different
    digests (false — not directly comparable), or an unpinned side (null —
    unknown, never assumed).

    \b
    Examples:
      nova experiment compare 01JX… 01JY… --metric exact_match
      nova experiment compare 01JX… 01JY… --require-comparable
    """
    from novafabric.eval.experiment import ExperimentError, load_experiment
    from novafabric.eval.experiment_compare import compare_experiments

    try:
        baseline_exp = load_experiment(baseline, experiments_dir)
        candidate_exp = load_experiment(candidate, experiments_dir)
        comparison = compare_experiments(
            baseline_exp, candidate_exp, metric=metric, p0=p0, p1=p1, alpha=alpha, beta=beta
        )
    except ValueError as exc:  # invalid p0/p1/alpha/beta from the SPRT primitive
        _fail(str(exc))
    except ExperimentError as exc:
        _fail(str(exc))
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(comparison.model_dump_json(indent=2) + "\n", encoding="utf-8")
    _print_comparison(comparison, as_json)
    _enforce_comparable(comparison, require_comparable)
    if comparison.exit_code != 0:
        raise typer.Exit(code=comparison.exit_code)
