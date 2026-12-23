from __future__ import annotations

import math
import sys
from importlib.metadata import entry_points
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from novafabric.cli.eval_compare import eval_compare_cmd
from novafabric.eval.runner import run_evals
from novafabric.evals import EvalResult, EvalSuiteError, load_eval_suite
from novafabric.evals._seal import broken_seal_finding, not_passed
from novafabric.registry.service import AssetNotFoundError

console = Console()
err_console = Console(stderr=True)


def _metrics_contradicting_pass(result: EvalResult) -> list[str]:
    """Names of the metrics that contradict a passing overall verdict.

    The EvalResult schema defines ``passed`` as true only when every metric passes
    its threshold, but the verdict and the metrics are both written by the suite
    adapter (a container suite prints them from inside its image). A result that
    says ``passed: true`` while a metric says ``passed: false``, or whose value is
    not a finite number (NaN compares false with every threshold), cannot be read
    as a pass. Empty when the verdict is FAIL or every metric agrees with it.
    """
    if not result.passed:
        return []
    return [m.name for m in result.metrics if not m.passed or not math.isfinite(m.value)]


def _inconsistent_metrics(result: EvalResult) -> list[str]:
    """Names of the metrics whose own ``passed`` flag disagrees with their value.

    The schema defines a metric's ``threshold`` as the minimum acceptable value and
    ``passed`` as ``value >= threshold``; the model has no lower-is-better field.
    Recomputed only when both numbers are finite: a non-finite value is caught by
    :func:`_metrics_contradicting_pass`, a non-finite threshold by
    :func:`_unverifiable_metrics`.
    """
    return [
        m.name
        for m in result.metrics
        if math.isfinite(m.value)
        and math.isfinite(m.threshold)
        and (m.value >= m.threshold) != m.passed
    ]


def _unverifiable_metrics(result: EvalResult) -> list[str]:
    """Names of the metrics whose threshold is not a finite number.

    ``threshold`` is required by the schema, so a NaN or infinite one is a malformed
    metric, not a missing threshold: its ``passed`` flag cannot be checked, and an
    unchecked flag is never read as a pass.
    """
    return [m.name for m in result.metrics if not math.isfinite(m.threshold)]

eval_app = typer.Typer(
    name="eval",
    help="Evaluation suite commands (ADR-0033)",
    no_args_is_help=True,
)

# NF-002/NF-010 evidence-grade evaluation (ADR-0099, experimental): signed eval cards
# + evidence-grade scores. Additive nested groups — `nova eval card …` / `nova eval score …`.
from novafabric.cli.eval_card import card_app, score_app  # noqa: E402
from novafabric.cli.eval_contamination import contamination_check_cmd  # noqa: E402
from novafabric.cli.eval_cost import eval_cost_cmd  # noqa: E402
from novafabric.cli.eval_dataset_version import dataset_version_app  # noqa: E402
from novafabric.cli.eval_evidence_gate import evidence_gate_cmd  # noqa: E402
from novafabric.cli.eval_inter_rater import eval_inter_rater_cmd  # noqa: E402
from novafabric.cli.eval_interop import export_inspect_cmd, import_inspect_cmd  # noqa: E402
from novafabric.cli.eval_offline import offline_cmd  # noqa: E402

eval_app.add_typer(card_app, name="card")
eval_app.add_typer(score_app, name="score")
eval_app.command("offline")(offline_cmd)
# Report-only: weighs the evidence under an experiment comparison.
eval_app.command("evidence-gate")(evidence_gate_cmd)
# NF-028 (ADR-0108): benchmark-contamination flag over dataset_provenance facets.
eval_app.command("contamination-check")(contamination_check_cmd)
# NF-024 (ADR-0108): Inspect-AI eval-log interop (score-level bridge).
eval_app.command("import-inspect")(import_inspect_cmd)
eval_app.command("export-inspect")(export_inspect_cmd)
# NF-229 (ADR-0154): self-reported eval-cost / compute disclosure.
eval_app.command("cost")(eval_cost_cmd)
# NF-224 (ADR-0154): human inter-rater agreement over the capsule's scores.
eval_app.command("inter-rater")(eval_inter_rater_cmd)
# NF-226 (ADR-0154): dataset-version chain integrity (split-swap detection).
eval_app.add_typer(dataset_version_app, name="dataset-version")


@eval_app.command("agent")
def eval_agent_cmd(
    asset_ref: str = typer.Argument(..., help="agent@version"),
) -> None:
    """Run the legacy asset-based evaluation suite (v0.1 interface).

    Prefer `nova eval run` for new work.

    Exit codes: 0 when every suite passes, 1 on FAIL (including a suite that is
    not installed) or when the asset is not found — usable as a CI gate.

    Scope: named asset.

    \b
    Examples:
      nova eval agent my-agent@v1
    """
    if "@" not in asset_ref:
        console.print("[red]Must specify version: agent@version[/red]")
        raise typer.Exit(code=1)

    name, agent_version = asset_ref.rsplit("@", 1)

    try:
        result = run_evals(name, agent_version)
    except AssetNotFoundError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1)

    status = "[green]PASS[/green]" if result["passed"] else "[red]FAIL[/red]"
    console.print(f"Eval result for {escape(f'{name}@{agent_version}')}: {status}")
    for suite in result.get("suites", []):
        icon = "✓" if suite["passed"] else "✗"
        console.print(
            f"  {icon} {escape(str(suite['suite_name']))}: {escape(str(suite.get('reason', '')))}"
        )
    if not result.get("suites"):
        console.print("  The asset declares no eval suites (spec.evals): nothing was evaluated.")

    # M9: the exit code carries the verdict, as `nova eval run` does — 0 on PASS,
    # 1 on FAIL — so the command can gate a CI step.
    if not result["passed"]:
        raise typer.Exit(code=1)


eval_app.command("compare")(eval_compare_cmd)


@eval_app.command("run")
def eval_run_cmd(
    capsule_path: Annotated[
        Path,
        typer.Argument(help="Path to the run capsule directory"),
    ],
    suite: Annotated[
        str,
        typer.Option("--suite", "-s", help="Suite ID to run (e.g. novafabric-smoke-v1)"),
    ],
    config: Annotated[
        Optional[list[str]],
        typer.Option(
            "--config",
            "-c",
            help="key=value config pairs passed to the adapter",
        ),
    ] = None,
    output: Annotated[
        Optional[Path],
        typer.Option("--output", "-o", help="Write EvalResult JSON to this file"),
    ] = None,
) -> None:
    """Run a standard evaluation suite against a capsule directory.

    Built-in suites: novafabric-smoke-v1, gaia-v1, swe-bench-verified-v1,
    agentbench-v1, mmlu-v1, truthful-qa-v1.
    Each suite runs inside an OCI-pinned container. Promotion is
    blocked by policy if a regression is detected.

    A capsule whose seal is present and does not verify is a FAIL, whatever the
    metrics say. An unsealed capsule is evaluated as before.

    Scope: single capsule.

    \b
    Examples:
      # Run the smoke suite (fast, no container required)
      nova eval run --suite novafabric-smoke-v1 path/to/my-capsule/

      # Run GAIA and write results to a file
      nova eval run --suite gaia-v1 --output results.json path/to/my-capsule/
    """
    # Parse --config key=value pairs
    config_dict: dict[str, str] = {}
    for entry in config or []:
        if "=" not in entry:
            err_console.print(
                f"[red]Invalid --config entry (expected key=value): {escape(repr(entry))}[/red]"
            )
            raise typer.Exit(code=1)
        k, _, v = entry.partition("=")
        config_dict[k.strip()] = v.strip()

    # Load the adapter
    try:
        adapter = load_eval_suite(suite)
    except EvalSuiteError as exc:
        err_console.print(f"[red]Error: {escape(str(exc))}[/red]")
        raise typer.Exit(code=1)

    # Read the seal before the suite reads the capsule.
    finding = broken_seal_finding(capsule_path)

    # Run the suite
    try:
        result = adapter.run(capsule_path, config_dict)
    except EvalSuiteError as exc:
        err_console.print(f"[red]Eval suite error: {escape(str(exc))}[/red]")
        raise typer.Exit(code=1)
    except Exception as exc:  # noqa: BLE001
        err_console.print(f"[red]Unexpected error running suite: {escape(str(exc))}[/red]")
        raise typer.Exit(code=1)

    # A PASS verdict its own metrics contradict is a FAIL: the exit code is the CI
    # gate, and it must not rest on a verdict the result itself disproves.
    # A metric whose flag disagrees with value >= threshold is inconsistent, and an
    # inconsistent result is never a PASS, whichever way the flag points.
    contradicting = _metrics_contradicting_pass(result)
    inconsistent = _inconsistent_metrics(result)
    unverifiable = _unverifiable_metrics(result)
    passed = result.passed and not contradicting and not inconsistent and not unverifiable
    if finding is not None:
        passed = False
        result = not_passed(result, finding)

    # ── Rich summary table ────────────────────────────────────────────────────
    # Every value below comes from the adapter or the capsule (a container suite
    # prints it, the smoke suite reads run_id from capsule.yaml): escape it, so
    # ``[/]`` in a run id is shown as text instead of crashing the render.
    oci_label = escape(result.oci_digest) if result.oci_digest else "host-env"
    passed_label = "[green]✓ PASS[/green]" if passed else "[red]✗ FAIL[/red]"

    summary = Table(title="Eval Run Summary", show_header=True, header_style="bold")
    summary.add_column("Field")
    summary.add_column("Value")
    summary.add_row("suite_id", escape(result.suite_id))
    summary.add_row("version", escape(result.suite_version))
    summary.add_row("oci_digest", oci_label)
    summary.add_row("capsule_id", escape(result.capsule_id))
    summary.add_row("result", passed_label)
    console.print(summary)

    metrics_table = Table(title="Metrics", show_header=True, header_style="bold")
    metrics_table.add_column("Metric")
    metrics_table.add_column("Value", justify="right")
    metrics_table.add_column("Threshold", justify="right")
    metrics_table.add_column("Unit")
    metrics_table.add_column("Passed")
    for m in result.metrics:
        passed_cell = "[green]✓[/green]" if m.passed else "[red]✗[/red]"
        metrics_table.add_row(
            escape(m.name), str(m.value), str(m.threshold), escape(m.unit), passed_cell
        )
    console.print(metrics_table)

    if finding is not None:
        err_console.print(f"[red]{escape(finding.message)}[/red]", soft_wrap=True)
    if contradicting:
        err_console.print(
            "[red]The suite reported PASS, but these metrics failed or are not a "
            f"finite number: {escape(', '.join(contradicting))}. Treating the run as "
            "FAIL.[/red]",
            soft_wrap=True,
        )
    if inconsistent:
        err_console.print(
            f"[red]Inconsistent metric: {escape(', '.join(inconsistent))}: the passed flag "
            "disagrees with value >= threshold. Treating the run as FAIL.[/red]",
            soft_wrap=True,
        )
    if unverifiable:
        err_console.print(
            f"[red]Unverifiable metric: {escape(', '.join(unverifiable))}: threshold is "
            "not a finite number. Treating the run as FAIL.[/red]",
            soft_wrap=True,
        )

    # ── Optional JSON output ──────────────────────────────────────────────────
    # The file keeps the suite's own record: it is the evidence of what the adapter
    # reported, and `nova eval compare` reads the metrics, not `passed`. The one
    # change is a broken seal, which the file records as not passed.
    if output is not None:
        try:
            output.write_text(result.model_dump_json(indent=2))
        except OSError as exc:
            # A missing directory, a directory path or no permission: name it and
            # exit 1, never a traceback. The verdict above was already printed, but
            # a run whose requested record was not written is not a success.
            err_console.print(
                f"[red]Error: could not write the result to {escape(str(output))}: "
                f"{escape(exc.strerror or str(exc))}[/red]",
                soft_wrap=True,
            )
            raise typer.Exit(code=1) from None
        console.print(f"[dim]Result written to {escape(str(output))}[/dim]")

    # Exit code reflects pass/fail
    if not passed:
        sys.exit(1)


@eval_app.command("list")
def eval_list_cmd() -> None:
    """List all registered evaluation suite adapters.

    Scope: global.

    \b
    Examples:
      nova eval list
    """
    _EP_GROUP = "novafabric.eval_suites"
    eps = entry_points(group=_EP_GROUP)
    ep_list = list(eps)

    if not ep_list:
        console.print("[yellow]No eval suite adapters registered.[/yellow]")
        console.print(
            f"[dim]Entry-point group: {_EP_GROUP}[/dim]"
        )
        raise typer.Exit(code=0)

    tbl = Table(
        title="Registered Eval Suites",
        show_header=True,
        header_style="bold cyan",
    )
    tbl.add_column("Suite ID", style="cyan")
    tbl.add_column("Version", justify="right")
    tbl.add_column("OCI Digest")
    tbl.add_column("Entry Point")

    errors: list[str] = []
    for ep in sorted(ep_list, key=lambda e: e.name):
        try:
            raw = ep.load()
            instance = raw() if callable(raw) else raw
            suite_id = instance.suite_id()
            version = instance.version()
            oci = instance.oci_digest() or "[dim]host-env[/dim]"
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{ep.name}: {exc}")
            tbl.add_row(ep.name, "[red]error[/red]", "—", ep.value)
            continue
        tbl.add_row(suite_id, version, oci, ep.value)

    console.print(tbl)

    if errors:
        console.print("\n[red]Load errors:[/red]")
        for e in errors:
            console.print(f"  [red]•[/red] {e}")
