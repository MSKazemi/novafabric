"""``nova lineage consume`` — run the NATS JetStream LineageConsumer as a
foreground daemon (cap-006, ADR-0061/ADR-0066/ADR-0219, experimental).

Before this command existed, ``LineageConsumer.run_from_nats()`` had no
deployable entrypoint anywhere in the CLI — it was only reachable from Python
code or tests, even though the consumer itself (extraction, cross-batch dedup,
and the KuzuDB bulk-COPY write path) was fully implemented and tested.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric._dsn import redact_url_credentials
from novafabric.cli._markup import safe
from novafabric.cli._path_arg import require_local_path, require_text

console = Console(emoji=False)


def consume_cmd(
    nats_url: Annotated[
        Optional[str],
        typer.Option("--nats-url", help="NATS URL (default: $NOVA_NATS_URL)"),
    ] = None,
    kuzu_path: Annotated[
        Optional[str],
        typer.Option(
            "--kuzu-path",
            help="KuzuDB directory to write lineage edges into "
            "(default: $NOVA_KUZU_PATH or .nova/kg/lineage.kuzu)",
        ),
    ] = None,
    subject: Annotated[
        str, typer.Option("--subject", help="NATS subject pattern to subscribe to")
    ] = "novafabric.lineage.>",
    batch_size: Annotated[
        int,
        typer.Option(
            "--batch-size", min=1, max=100_000, help="Max messages pulled per NATS fetch"
        ),
    ] = 500,
    fetch_timeout: Annotated[
        float,
        typer.Option(
            "--fetch-timeout", min=0.001, max=86_400, help="Seconds to wait per NATS fetch"
        ),
    ] = 1.0,
    flush_batch_size: Annotated[
        int,
        typer.Option(
            "--flush-batch-size",
            min=1,
            help="Edges to accumulate before a KuzuDB COPY flush "
            "(2,000+ recommended — see bench/lineage/MEASURED_CEILING.md)",
        ),
    ] = 2000,
    flush_interval_s: Annotated[
        float,
        typer.Option(
            "--flush-interval-s",
            min=0.0,
            help="Max seconds between KuzuDB flushes even below --flush-batch-size",
        ),
    ] = 15.0,
) -> None:
    """Run the LineageConsumer NATS JetStream pull consumer in the foreground.

    Pulls capsule events from NATS JetStream, derives lineage edges, and
    bulk-COPYs them into KuzuDB on a size-or-time flush trigger. Runs until
    interrupted (Ctrl-C). Requires the scale extra (nats-py) and the
    scale-kg extra (kuzu) — see pyproject.toml.

    Producer taxonomy note (resolved 2026-07-30, ADR-0220): the real event
    producer (capture/orchestrator.py's SpoolSink calls, forwarded verbatim
    by the Go novafabric-spool-forwarder) now emits the canonical
    RunStarted/RunCompleted/RunFailed event types this consumer recognizes,
    with parent_run_id/global_run_id populated — SPAWNED_BY edges derive
    correctly from real captured runs. As of the same ADR-0220 follow-up, the
    producer also re-emits per-call ModelCallCompleted/ModelCallFailed/
    ToolCallCompleted/ToolCallFailed events (consumed by `nova kg ingest
    --source nats`, not by this consumer, which only matches on RunStarted/
    ArtifactProduced/ArtifactConsumed) — only run-boundary (SPAWNED_BY) edges
    are available from *this* consumer; ArtifactProduced/Consumed edges
    require a producer that emits those event types, which none currently
    does.

    Scope: cluster-scale deployment (long-running daemon, not local-mode).

    \b
    Examples:
      nova lineage consume
      nova lineage consume --nats-url nats://hub.example.com:4222 \\
        --kuzu-path /var/lib/novafabric/lineage.kuzu
      nova lineage consume --flush-batch-size 5000 --flush-interval-s 30
    """
    require_local_path(kuzu_path, "--kuzu-path")
    # An unset variable gives "", which was read as "use the default".
    require_text(kuzu_path, "--kuzu-path")
    require_text(nats_url, "--nats-url")
    require_text(subject, "--subject")
    from novafabric.evidence_fabric.rebuild import subject_problem
    from novafabric.lineage.consumer import LineageConsumer

    if (problem := subject_problem(subject)) is not None:
        typer.echo(f"error: --subject {subject!r} {problem}.", err=True)
        raise typer.Exit(code=2)

    # nats-py, KuzuDB and a missing extra: none of them is worth a traceback.
    expected: tuple[type[Exception], ...] = (OSError, RuntimeError)
    try:
        from nats.errors import Error as NatsError

        expected = (*expected, NatsError)
    except ImportError:  # run_from_nats reports the missing extra
        pass

    try:
        consumer = LineageConsumer(nats_url=nats_url, kuzu_path=kuzu_path)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from None
    if consumer.refusal is not None:
        console.print(f"[red]{safe(consumer.refusal)}[/red]")
        raise typer.Exit(1)
    console.print(
        f"[dim]nova lineage consume: nats={safe(redact_url_credentials(consumer.nats_url))} "
        f"kuzu={safe(consumer.kuzu_path)} subject={safe(repr(subject))}[/dim]"
    )
    try:
        # KuzuDB creates its file, not the directories above it; the default path
        # (.nova/kg/lineage.kuzu) names two that a new working directory lacks.
        Path(consumer.kuzu_path or ".").parent.mkdir(parents=True, exist_ok=True)
        asyncio.run(
            consumer.run_from_nats(
                subject=subject,
                batch_size=batch_size,
                fetch_timeout=fetch_timeout,
                flush_batch_size=flush_batch_size,
                flush_interval_s=flush_interval_s,
            )
        )
    except KeyboardInterrupt:
        pass
    except expected as exc:
        detail = redact_url_credentials(str(exc))
        console.print(
            f"[red]nova lineage consume failed:[/red] {safe(type(exc).__name__)}: {safe(detail)}",
            soft_wrap=True,
        )
        raise typer.Exit(1) from exc
    finally:
        console.print("\n[dim]nova lineage consume stopped.[/dim]")
