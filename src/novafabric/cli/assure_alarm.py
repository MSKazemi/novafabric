"""nova assure-alarm — the standing production regression alarm (ADR-0147 D4, NF-156).

Runs the shipped Wilson + Wald-SPRT primitive over a window of run outcomes and
emits `no-regression` / `regression` / `inconclusive`, firing **only** on a
statistically significant regression. A single-run dip does not fire — that is why
this reuses the SPRT instead of thresholding a delta.

⚠ **Polarity.** Outcomes are `1 = healthy` by default. If your window is drift flags
(`1 = drifted`), pass `--drift-flags`; feeding them raw inverts the alarm silently,
so it would fire on improvement and stay quiet on a real regression.

⚠ **This is not the promote gate.** ADR-0147 D4 keeps ADR-0080 unchanged, so this
never uses the gate's exit-code contract. It exits `1` when the alarm fires, because
an alarm exists to be noticed, and `0` otherwise — including on `inconclusive`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console

from novafabric.assure._honesty import HONESTY_LINE
from novafabric.assure.alarm import (
    AlarmError,
    AlarmVerdict,
    alarm_record,
    evaluate_document,
    window_outcomes,
)
from novafabric.cli._markup import safe as escape
from novafabric.cli._output import emit_json

app = typer.Typer(
    name="assure-alarm",
    help="Standing production regression alarm (experimental, ADR-0147 NF-156).",
    no_args_is_help=True,
)

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


@app.command("check")
def check(
    window: Annotated[
        Path,
        typer.Option(
            "--window",
            help='JSON: {"metric": "...", "baseline": [1,0,...], "window": [1,0,...]}',
        ),
    ],
    drift_flags: Annotated[
        bool,
        typer.Option(
            "--drift-flags",
            help="Outcomes are 1 = drifted rather than 1 = healthy; both are inverted.",
        ),
    ] = False,
    p0: Annotated[
        float | None, typer.Option("--p0", help="SPRT null pass-rate.")
    ] = None,
    p1: Annotated[
        float | None, typer.Option("--p1", help="SPRT alternative pass-rate.")
    ] = None,
) -> None:
    """Evaluate the standing regression alarm over a window."""
    if not window.is_file():
        err_console.print(f"[red]Window document not found:[/red] {escape(str(window))}")
        raise typer.Exit(2)
    try:
        doc: Any = json.loads(window.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        err_console.print(
            f"[red]Could not read the window:[/red] {escape(str(window))} is not UTF-8 text"
        )
        raise typer.Exit(2) from exc
    except (OSError, json.JSONDecodeError) as exc:
        err_console.print(f"[red]Could not read the window:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from exc
    if not isinstance(doc, dict):
        err_console.print("[red]Window document must be a JSON object.[/red]")
        raise typer.Exit(2)

    try:
        window_outcomes(doc)
    except AlarmError as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(2) from exc

    try:
        alarm = evaluate_document(doc, drift_flags=drift_flags, p0=p0, p1=p1)
    except AlarmError as exc:
        err_console.print(f"[red]Cannot evaluate the alarm:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from exc

    emit_json(json.dumps(alarm_record(alarm)))
    if alarm.verdict is AlarmVerdict.inconclusive:
        err_console.print(
            "[yellow]inconclusive[/yellow] — not enough evidence yet; "
            "this is not a regression."
        )
    err_console.print(f"[dim]{escape(HONESTY_LINE)}[/dim]")

    if alarm.fired:
        err_console.print(
            f"[red]ALARM:[/red] statistically significant regression in "
            f"{escape(alarm.metric)} ({escape(alarm.window_successes)}/{escape(alarm.window_n)} vs "
            f"baseline {escape(alarm.baseline_successes)}/{escape(alarm.baseline_n)})"
        )
        raise typer.Exit(1)
