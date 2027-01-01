"""``nova collector`` — event-buffer operations (experimental, ADR-0020).

Productized from the SPK-COL spike outcomes (gap-002): offset-replay rebuild
of the durable JetStream buffer. Requires ``novafabric[scale]`` for the
NATS client.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric.cli._markup import safe
from novafabric.cli._path_arg import (
    non_empty_path,
    require_text,
    require_writable_directory,
    require_writable_file,
)

console = Console(emoji=False)

collector_app = typer.Typer(
    help=(
        "Cluster collector buffer operations (experimental, ADR-0020): "
        "offset-replay rebuild of the durable event buffer."
    ),
    no_args_is_help=True,
)


@collector_app.callback()
def _collector_callback() -> None:
    """Event-buffer operations for the cluster collector (experimental)."""


@collector_app.command("rebuild")
def collector_rebuild_cmd(
    target: Annotated[
        Path,
        typer.Option(
            "--target",
            help="Directory to materialize per-run JSONL into",
            parser=non_empty_path,
            metavar="PATH",
        ),
    ],
    nats_url: Annotated[
        Optional[str],
        typer.Option("--nats-url", help="Broker URL (default: $NOVA_NATS_URL)"),
    ] = None,
    stream: Annotated[
        Optional[str],
        typer.Option(
            "--stream",
            help="JetStream stream (default: $NOVA_NATS_STREAM or NOVA_EVIDENCE)",
        ),
    ] = None,
    subject: Annotated[
        Optional[str],
        typer.Option(
            "--subject",
            help="Subject filter (default: $NOVA_NATS_SUBJECT or nova.evidence.>)",
        ),
    ] = None,
    report_path: Annotated[
        Optional[Path],
        typer.Option("--report", help="Write the RebuildReport JSON here"),
    ] = None,
) -> None:
    """Rebuild the downstream store by replaying the buffer from offset 0.

    Replays every event in the durable JetStream buffer (run_id-keyed,
    SI-1) into per-run JSONL files, reporting per-run sha256 digests and
    seq-order preservation — the SPK-COL-1-proven rebuild path.

    Scope: event buffer → local directory. Requires novafabric\\[scale].

    \b
    Examples:
      nova collector rebuild --target ./rebuilt
      nova collector rebuild --target ./rebuilt --stream NOVA_EVIDENCE --report report.json
    """
    from novafabric.evidence_fabric.rebuild import (
        OffsetReplayRebuilder,
        RebuildError,
        RebuildInputError,
    )

    # An unset variable gives "", which was read as "use the default broker".
    require_text(nats_url, "--nats-url")
    require_writable_directory(target, "--target")
    # The rebuild creates --target, so a report directly in it needs no directory yet.
    require_writable_file(
        report_path,
        "--report",
        creates_parents=report_path is not None and report_path.parent == target,
    )

    try:
        rebuilder = OffsetReplayRebuilder(nats_url=nats_url, stream=stream, subject=subject)
    except RebuildInputError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from None
    try:
        report = asyncio.run(rebuilder.rebuild(target))
    except RebuildError as exc:
        console.print(f"[red]✗[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    except OSError as exc:  # the broker's own errors are RebuildError
        console.print(
            f"[red]✗[/red] cannot write to --target {safe(target)}: {safe(exc)}", soft_wrap=True
        )
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]✓[/green] Replayed {safe(report.events_replayed)} event(s) into "
        f"{safe(report.target_dir)} ({len(report.runs)} run partition(s))"
    )
    if not report.events_replayed:
        typer.echo(
            f"warning: no event in stream {report.stream} matches subject {report.subject}",
            err=True,
        )
    for run in report.runs:
        flag = "" if run.order_preserved else "  [red]ORDER VIOLATION[/red]"
        console.print(
            f"  {safe(run.run_id)}: {safe(run.events)} events  "
            f"sha256={safe(run.sha256[:16])}…{flag}"
        )
    if report.conflicting_event_ids:
        shown = ", ".join(event_id[:80] for event_id in report.conflicting_event_ids[:5])
        console.print(
            f"[yellow]Warning:[/yellow] {len(report.conflicting_event_ids)} event id(s) name "
            f"more than one event; every copy was kept: {safe(shown)}",
            soft_wrap=True,
        )
    if report_path is not None:
        report_path.write_text(report.model_dump_json(indent=2) + "\n")
        console.print(f"Report written to {safe(report_path)}")
    if not report.order_preserved:
        raise typer.Exit(code=2)
