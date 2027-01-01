"""nova kg — Capsule Knowledge Graph commands.

Requires novafabric[scale-kg] (kuzu>=0.11.3).
Commands work without kuzu installed — they emit a clear ImportError message.

Tier 2 (alias table) and Tier 3 (entity review queue) use SQLite and require
no extra dependencies.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, NoReturn, Optional

if TYPE_CHECKING:
    from novafabric.kg.spkg.graph_store import SpkgGraphStore
    from novafabric.kg.store import KGStore

import typer
from rich.console import Console
from rich.table import Table

from novafabric._oneline import printable
from novafabric._safe_path import is_safe_path_segment
from novafabric.cli._capsule_check import (
    require_readable_capsule,
    require_readable_seal,
    say_broken_seal,
    unusable_seal_problem,
)
from novafabric.cli._capsule_ref import CapsuleRefError, resolve_capsule_ref
from novafabric.cli._extras import install_command
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import (
    require_choice,
    require_local_path,
    require_sqlite_database,
)
from novafabric.kg.reports import agent_report

console = Console(emoji=False)
logger = logging.getLogger(__name__)

_DEFAULT_KG_PATH = ".nova/kg/nova_kg.kuzu"
_DEFAULT_ALIAS_DB_PATH = ".nova/kg/alias.db"
_DEFAULT_QUEUE_DB_PATH = ".nova/kg/review_queue.db"

_KgPathArg = Annotated[
    str,
    typer.Option(
        "--path",
        envvar="NOVA_KG_PATH",
        help="KuzuDB path for the capsule knowledge graph.",
        show_default=True,
    ),
]

_AliasDBAr = Annotated[
    str,
    typer.Option(
        "--alias-db",
        envvar="NOVA_KG_ALIAS_DB",
        help="SQLite path for the Tier-2 alias table.",
        show_default=True,
    ),
]

_QueueDBAr = Annotated[
    str,
    typer.Option(
        "--queue-db",
        envvar="NOVA_KG_QUEUE_DB",
        help="SQLite path for the Tier-3 entity review queue.",
        show_default=True,
    ),
]


kg_app = typer.Typer(
    name="kg",
    help="Capsule Knowledge Graph: ingest, query, and inspect (requires novafabric\\[scale-kg]).",
    no_args_is_help=True,
)

# Sub-app for alias management (Tier 2)
alias_app = typer.Typer(
    name="alias",
    help="Manage the Tier-2 entity alias table (SQLite-backed).",
    no_args_is_help=True,
)
kg_app.add_typer(alias_app, name="alias")

# Sub-app for entity review queue (Tier 3)
queue_app = typer.Typer(
    name="entity-queue",
    help="Manage the Tier-3 entity human review queue (SQLite-backed).",
    no_args_is_help=True,
)
kg_app.add_typer(queue_app, name="entity-queue")


#: Capsules left out of the graph that `nova kg status` names; it counts them all.
_LEFT_OUT_SHOWN = 20


def _store_is_built(ctx: typer.Context, path: str) -> bool:
    """False when the default graph is not there yet; exit 1 when a named one is not.

    Opening a store creates an absent one, so a read of a mistyped path looked empty.
    """
    if Path(path).exists():
        return True
    source = ctx.get_parameter_source("path")
    if source is not None and source.name == "DEFAULT":
        return False
    console.print(
        f"[red]Error:[/red] KG store error: no knowledge graph at {escape(path)}",
        highlight=False,
        soft_wrap=True,
    )
    raise typer.Exit(1)


def _open_store(path: str) -> KGStore:
    """Open (or create) the store at *path*; exit 1 with the reason when it cannot be opened."""
    try:
        from novafabric.kg.store import KGStore  # noqa: PLC0415

        store = KGStore(path)
        store.init_schema()
    # The constructor imports kuzu; it is also what refuses a file or a locked database.
    except (ImportError, RuntimeError) as exc:
        console.print(f"[red]Error:[/red] {escape(exc)}", highlight=False, soft_wrap=True)
        raise typer.Exit(1)
    return store


# ---------------------------------------------------------------------------
# nova kg init
# ---------------------------------------------------------------------------


@kg_app.command("init")
def kg_init_cmd(
    path: _KgPathArg = _DEFAULT_KG_PATH,
) -> None:
    """Initialise a new Capsule Knowledge Graph store.

    Creates the KuzuDB database and alias/review-queue SQLite tables.
    Safe to run multiple times — all DDL statements use IF NOT EXISTS.

    Scope: global (creates the KG store at --path).

    \b
    Examples:
      nova kg init
      nova kg init --path /custom/kg/store
    """
    require_local_path(path, "--path")
    _open_store(path)
    console.print(f"[green]KG schema initialised at[/green] {escape(path)}")


def _print_left_out(store: Path) -> None:
    """Name the capsules `nova serve` left out: the counts above do not hold them."""
    from novafabric.kg.ingest_tracker import read_left_out  # noqa: PLC0415

    rows = read_left_out(store)
    if not rows:
        return
    console.print(f"[yellow]Warning:[/yellow] {len(rows)} capsule(s) left out of this graph:")
    for row in rows[:_LEFT_OUT_SHOWN]:
        console.print(
            f"  {escape(row.capsule_path)}: {escape(row.reason)} ({escape(row.since)})",
            highlight=False, soft_wrap=True,
        )
    if len(rows) > _LEFT_OUT_SHOWN:
        console.print(f"  and {int(len(rows) - _LEFT_OUT_SHOWN)} more")
    console.print("  To try one again: nova kg ingest CAPSULE_DIR --path PATH", highlight=False)


# ---------------------------------------------------------------------------
# nova kg status
# ---------------------------------------------------------------------------


@kg_app.command("status")
def kg_status_cmd(
    ctx: typer.Context,
    path: _KgPathArg = _DEFAULT_KG_PATH,
) -> None:
    """Show KG store health and node/edge statistics.

    Scope: knowledge graph.

    \b
    Examples:
      nova kg status
      nova kg status --path /custom/kg/store
    """
    require_local_path(path, "--path")
    try:
        from novafabric.kg.store import KGStore
    except ImportError as exc:
        console.print(f"[red]Error:[/red] {escape(exc)}", highlight=False, soft_wrap=True)
        raise typer.Exit(1)

    if not _store_is_built(ctx, path):
        # Opening it would create it, and a new store has no tables to report on.
        console.print(f"No graph built yet at {escape(path)}.", soft_wrap=True)
        return
    try:
        store = KGStore(path, read_only=True)
        status = store.get_status()
        health = status.get("store_health", "unknown")
        color = "green" if health == "ok" else "red"
        console.print(f"[{escape(color)}]KG store health:[/{escape(color)}] {escape(health)}")
        console.print(f"  db_path:    {escape(status.get('db_path'))}")
        if "edge_count" in status:
            console.print(f"  edge_count: {escape(status['edge_count'])}")
        node_counts = status.get("node_counts", {})
        if node_counts:
            tbl = Table(title="Node counts per layer", show_header=True)
            tbl.add_column("Node type")
            tbl.add_column("Count", justify="right")
            for label, cnt in node_counts.items():
                tbl.add_row(label, str(cnt))
            console.print(tbl)
        _print_left_out(Path(path))
        if status.get("error"):
            console.print(
                f"[red]Error:[/red] {escape(status['error'])}", highlight=False, soft_wrap=True
            )
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except Exception as exc:
        console.print(f"[red]Error:[/red] {escape(exc)}", highlight=False, soft_wrap=True)
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# nova kg ingest
# ---------------------------------------------------------------------------


@kg_app.command("ingest")
def kg_ingest_cmd(
    capsule_dir: Annotated[
        Optional[Path],
        typer.Argument(
            help=(
                "Path to a capsule directory (local-dir source mode).  "
                "Omit when using --source nats or --all."
            ),
        ),
    ] = None,
    path: _KgPathArg = _DEFAULT_KG_PATH,
    novaseal_verified: Annotated[
        bool,
        typer.Option(
            "--verified/--no-verified",
            help="Mark all events as NovaSeal-verified (sets confidence=1.0).",
        ),
    ] = False,
    all_capsules: Annotated[
        bool,
        typer.Option(
            "--all",
            help=(
                "Ingest ALL capsule directories under --capsule-dir "
                "(default: $NOVAFABRIC_CAPSULE_DIR or $NOVAFABRIC_HOME/capsules). "
                "Takes neither CAPSULE_DIR nor --source nats."
            ),
        ),
    ] = False,
    capsule_dir_base: Annotated[
        Optional[Path],
        typer.Option(
            "--capsule-dir",
            help=(
                "Base directory to scan when using --all. "
                "Defaults to $NOVAFABRIC_CAPSULE_DIR or $NOVAFABRIC_HOME/capsules."
            ),
        ),
    ] = None,
    source: Annotated[
        str,
        typer.Option(
            "--source",
            help=(
                "Event source type: 'local-dir' (default) or 'nats'. "
                "When 'nats', supply --nats-url and --nats-subject."
            ),
        ),
    ] = "local-dir",
    nats_url: Annotated[
        str,
        typer.Option(
            "--nats-url",
            help="NATS server URL (used with --source nats).",
        ),
    ] = "nats://localhost:4222",
    nats_subject: Annotated[
        str,
        typer.Option(
            "--nats-subject",
            help="NATS JetStream subject to consume (used with --source nats).",
        ),
    ] = "nova.kg.events",
) -> None:
    """Ingest capsule events into the Knowledge Graph.

    Three modes:
      Local-dir   nova kg ingest path/to/capsule/
      Bulk        nova kg ingest --all
      NATS stream nova kg ingest --source nats --nats-url nats://localhost:4222

    Scope: one or more capsules (or NATS stream).

    Model/tool-call granularity via --source nats (2026-07-30, ADR-0220
    follow-up): capture/orchestrator.py's real producer now re-emits each
    locally-captured model/tool call as a ModelCallCompleted/ModelCallFailed/
    ToolCallCompleted/ToolCallFailed spool event once the run finishes
    (no *Started variant — the source data has one record per completed/
    failed call, never a separate start event), so this ingestion path
    produces real CALLS/USES_TOOL edges from real NATS traffic. EndpointRouted
    is still never emitted by any producer. --source local-dir and --all read
    the same underlying model-calls.jsonl/tool-calls.jsonl files directly and
    were unaffected either way.

    \b
    Examples:
      # Ingest a single capsule
      nova kg ingest path/to/my-capsule/

      # Ingest all capsules in the default capsule directory
      nova kg ingest --all

      # Ingest from a NATS JetStream subject
      nova kg ingest --source nats --nats-url nats://localhost:4222
    """
    require_local_path(capsule_dir_base, "--capsule-dir")
    require_local_path(path, "--path")
    # ── --all mode ──────────────────────────────────────────────────────────
    if all_capsules:
        # Ignoring either one ran a bulk ingest the caller had not asked for.
        if source != "local-dir":
            raise typer.BadParameter("--all reads capsule directories; it takes no --source")
        if capsule_dir is not None:
            raise typer.BadParameter("--all and CAPSULE_DIR are mutually exclusive")
        from rich.progress import Progress, SpinnerColumn, TextColumn  # noqa: PLC0415

        from novafabric._paths import default_capsule_dir  # noqa: PLC0415

        base = capsule_dir_base or default_capsule_dir()
        if not base.is_dir():
            console.print(
                f"[red]Error:[/red] Capsule base directory not found: {escape(base)}",
                highlight=False,
            )
            raise typer.Exit(1)

        try:
            from novafabric.kg.capsule_ingest import ingest_capsule_dir  # noqa: PLC0415
            from novafabric.kg.ingest_tracker import note_ingested  # noqa: PLC0415
            from novafabric.kg.pipeline import KGIngestionPipeline  # noqa: PLC0415
        except ImportError as exc:
            console.print(f"[red]Error:[/red] {escape(exc)}", highlight=False, soft_wrap=True)
            raise typer.Exit(1)
        from novafabric.trust.novaseal.removed_seal import ConfiguredLog  # noqa: PLC0415

        store = _open_store(path)
        pipeline = KGIngestionPipeline(store)
        # KG ingest reads model-calls.jsonl / tool-calls.jsonl / events.jsonl
        # directly and never reads capsule.yaml, so discover capsule dirs by the
        # presence of an ingestable event file rather than requiring a manifest
        # (which would skip event-only capture dirs). Real capsules always have
        # capsule.yaml too, so this is a strict superset of the manifest scan.
        from novafabric.serve.capsule_loader import (  # noqa: PLC0415
            discover_ingestable_dirs,
        )
        dirs = discover_ingestable_dirs(base)

        total_ingested = 0
        total_skipped = 0
        total_written = 0
        failed = 0
        refused: list[str] = []
        read: list[Path] = []

        with Progress(
            SpinnerColumn(),
            TextColumn("{task.description}", style="progress.description", markup=False),
            console=console,
            transient=True,
        ) as progress:
            ptask = progress.add_task(f"Ingesting {len(dirs)} capsule(s)…", total=len(dirs))
            for i, cdir in enumerate(dirs, 1):
                progress.update(ptask, description=f"[{i}/{len(dirs)}] {printable(cdir.name)}")
                problem = unusable_seal_problem(cdir)
                if problem is not None:
                    refused.append(problem)
                    failed += 1
                    progress.advance(ptask)
                    continue
                read.append(cdir)
                try:
                    result = ingest_capsule_dir(
                        pipeline, cdir, novaseal_valid=novaseal_verified,
                        operation="nova kg ingest",
                    )
                    if len(result.unreadable) < len(result.files):
                        note_ingested(Path(path), str(cdir.resolve()))
                    total_ingested += result.ingested
                    total_skipped += result.skipped + len(result.unreadable)
                    total_written += result.written
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Failed to ingest %s: %s", cdir.name, exc)
                    failed += 1
                progress.advance(ptask)

        for problem in refused:
            typer.echo(f"error: {problem}", err=True)
        seal_log = ConfiguredLog()
        for cdir in read:
            say_broken_seal(cdir, run_log=seal_log)
        console.print(
            f"Bulk ingest complete: [cyan]{len(dirs)}[/cyan] capsule(s) scanned · "
            f"[green]{escape(total_ingested)}[/green] events ingested · "
            f"[green]{escape(total_written)}[/green] KG edges written · "
            f"[yellow]{escape(total_skipped)}[/yellow] skipped · "
            f"[red]{escape(failed)}[/red] failed"
        )
        return

    if source not in ("local-dir", "nats"):
        raise typer.BadParameter("--source must be 'local-dir' or 'nats'")

    # Validate early: for local-dir mode, CAPSULE_DIR must be provided.
    if source == "local-dir" and capsule_dir is None:
        console.print(
            "[red]Error:[/red] CAPSULE_DIR is required for --source local-dir "
            "(or use --all to ingest all capsule directories).",
            highlight=False,
        )
        raise typer.Exit(1)
    if source == "local-dir" and capsule_dir is not None:  # before the store is created
        require_readable_seal(capsule_dir, code=2)

    import asyncio
    from typing import Any as _Any
    from typing import Coroutine as _Coroutine

    def _run_async(coro: _Coroutine[_Any, _Any, int]) -> int:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    try:
        from novafabric.kg.pipeline import KGIngestionPipeline
    except ImportError as exc:
        console.print(f"[red]Error:[/red] {escape(exc)}", highlight=False, soft_wrap=True)
        raise typer.Exit(1)

    store = _open_store(path)
    pipeline = KGIngestionPipeline(store)

    if source == "nats":
        try:
            import nats  # noqa: F401, PLC0415 — without it the drain yields nothing

            from novafabric.kg.consumer import (  # noqa: PLC0415
                CapsuleEventConsumer,
                NatsIngestError,
            )
        except ImportError as exc:
            console.print(f"[red]Error:[/red] {escape(exc)}", highlight=False, soft_wrap=True)
            raise typer.Exit(1)

        # Events that added an edge, and those that did not; ``batch_*``: not stored yet.
        stored = batch = written = 0
        skipped = batch_skipped = 0
        unstored = False

        def _flush() -> bool:
            # Called before the batch is acked (a failed write must not lose it).
            nonlocal stored, batch, written, unstored, skipped, batch_skipped
            unstored = True  # stays set if the flush raises
            written += pipeline.flush_to_store()
            unstored = pipeline.pending_count > 0
            if not unstored:
                stored, batch = stored + batch, 0
                skipped, batch_skipped = skipped + batch_skipped, 0
            return not unstored

        consumer = CapsuleEventConsumer()

        async def _run_nats() -> int:
            nonlocal batch, batch_skipped
            async for event in consumer.iter_from_nats(
                nats_url, nats_subject, flush=_flush
            ):
                if pipeline.ingest_event(event, novaseal_valid=novaseal_verified):
                    batch += 1
                else:
                    batch_skipped += 1
            return stored

        failure: str | None = None
        try:
            ingested = _run_async(_run_nats())
        except NatsIngestError as exc:
            failure, ingested = str(exc), stored
        console.print(
            f"Ingested [cyan]{escape(ingested)}[/cyan] NATS events → "
            f"wrote [green]{escape(written)}[/green] KG edge updates to {escape(path)}"
        )
        if skipped:
            console.print(
                f"Skipped {escape(skipped)} event(s) that add no KG edge: another event type "
                "(a run start or end, for example), or no agent, model, tool or endpoint named.",
                highlight=False,
            )
        if consumer.unusable_messages:
            console.print(
                f"[yellow]Warning:[/yellow] {escape(consumer.unusable_messages)} message(s) held "
                "no JSON event object and will not be delivered again; the stream has them.",
                highlight=False,
            )
        if failure is not None:
            console.print("NATS ingest failed: " + failure, style="red", markup=False)
            raise typer.Exit(1)
        if unstored:
            console.print(
                "[red]Error:[/red] a batch could not be written to the KG; its "
                "messages were not acknowledged and will be redelivered.",
                highlight=False,
            )
            raise typer.Exit(1)
        return

    # Local-dir mode (default)
    # capsule_dir is guaranteed non-None here (checked above before kuzu import)
    assert capsule_dir is not None  # noqa: S101

    if not capsule_dir.is_dir():
        console.print(
            f"[red]Error:[/red] {escape(capsule_dir)} is not a directory.",
            highlight=False,
        )
        raise typer.Exit(1)

    from novafabric._capsule_incomplete import UnredactedCapsuleError  # noqa: PLC0415
    from novafabric.kg.capsule_ingest import (  # noqa: PLC0415
        capsule_event_files,
        ingest_capsule_dir,
    )

    # model-calls.jsonl + tool-calls.jsonl (preferred), events.jsonl when neither exists.
    if not capsule_event_files(capsule_dir):
        console.print(
            f"[red]Error:[/red] No events file found in {escape(capsule_dir)} "
            "(expected model-calls.jsonl, tool-calls.jsonl, or events.jsonl).",
            highlight=False,
        )
        raise typer.Exit(1)

    try:
        result = ingest_capsule_dir(
            pipeline, capsule_dir, novaseal_valid=novaseal_verified, operation="nova kg ingest"
        )
    except UnredactedCapsuleError as exc:
        console.print(str(exc), style="red", markup=False)
        raise typer.Exit(1) from exc
    from novafabric.kg.ingest_tracker import note_ingested  # noqa: PLC0415

    if len(result.unreadable) < len(result.files):
        note_ingested(Path(path), str(capsule_dir.resolve()))
    for name in result.unreadable:
        console.print(
            f"[yellow]Warning:[/yellow] {escape(name)} is a link, FIFO or directory — not read.",
            highlight=False,
        )
    console.print(
        f"Ingested [cyan]{escape(result.ingested)}[/cyan] events "
        f"([yellow]{escape(result.skipped)}[/yellow] skipped) → "
        f"wrote [green]{escape(result.written)}[/green] KG edges to {escape(path)}"
    )


# ---------------------------------------------------------------------------
# nova kg query
# ---------------------------------------------------------------------------


@kg_app.command("query")
def kg_query_cmd(
    ctx: typer.Context,
    agent_id: Annotated[
        str,
        typer.Argument(help="Agent ID to query."),
    ],
    path: _KgPathArg = _DEFAULT_KG_PATH,
    output: Annotated[
        str,
        typer.Option("--output", "-o", help="Output format: json|text"),
    ] = "json",
) -> None:
    """Query models and tools called by an agent.

    Scope: single agent (reads from the KG store).

    \b
    Examples:
      nova kg query my-agent-id
      nova kg query my-agent-id --output text
    """
    require_choice(output, "--output", ("json", "text"))
    require_local_path(path, "--path")
    try:
        from novafabric.kg.store import KGStore
    except ImportError as exc:
        console.print(f"[red]Error:[/red] {escape(exc)}", highlight=False, soft_wrap=True)
        raise typer.Exit(1)

    built = _store_is_built(ctx, path)
    try:
        # Opening a store creates an absent one: a query does not.
        result: dict[str, Any] = {
            "agent_id": agent_id, "models": [], "tools": [], "mcp_servers": []
        }
        if built:
            result = agent_report(KGStore(path, read_only=True), agent_id)
        models, tools, mcp_servers = result["models"], result["tools"], result["mcp_servers"]
        if output == "json":
            typer.echo(json.dumps(result, indent=2))
        else:
            if models:
                console.print(f"\n[bold]Models called by {escape(agent_id)}:[/bold]")
                for row in models:
                    console.print(
                        f"  {escape(row['model_id'])}  calls={escape(row['call_count'])}  "
                        f"confidence={row['confidence']:.2f}"
                    )
            if tools:
                console.print(f"\n[bold]Tools used by {escape(agent_id)}:[/bold]")
                for row in tools:
                    console.print(
                        f"  {escape(row['tool_id'])}  calls={escape(row['call_count'])}  "
                        f"confidence={row['confidence']:.2f}"
                    )
            if mcp_servers:
                console.print(f"\n[bold]MCP servers reachable from {escape(agent_id)}:[/bold]")
                for row in mcp_servers:
                    console.print(
                        f"  {row['server_id']}  calls={row['call_count']}"
                        + (
                            f"  inferred={row['inferred_call_count']}"
                            if row["inferred_call_count"]
                            else ""
                        )
                    )
            if not models and not tools and not mcp_servers:
                console.print(f"No KG entries found for agent {escape(repr(agent_id))}")
    except Exception as exc:
        console.print(f"[red]Error:[/red] {escape(exc)}", highlight=False, soft_wrap=True)
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# nova kg audit
# ---------------------------------------------------------------------------


@kg_app.command("audit")
def kg_audit_cmd(
    ctx: typer.Context,
    path: _KgPathArg = _DEFAULT_KG_PATH,
    output: Annotated[
        str,
        typer.Option("--output", "-o", help="Output format: json|text"),
    ] = "text",
) -> None:
    """Check KG health: node/edge counts, zero-call-count anomalies.

    Exit code 0 = no issues found.
    Exit code 1 = issues detected (see output for details).

    Scope: knowledge graph (reads the full KG store).

    \b
    Examples:
      nova kg audit
      nova kg audit --output json
    """
    require_choice(output, "--output", ("json", "text"))
    require_local_path(path, "--path")
    try:
        from novafabric.kg.store import KGStore
    except ImportError as exc:
        console.print(f"[red]Error:[/red] {escape(exc)}", highlight=False, soft_wrap=True)
        raise typer.Exit(1)

    if not _store_is_built(ctx, path):
        if output == "json":
            typer.echo(json.dumps({"store_health": "absent", "db_path": path, "issues": []}))
        else:
            console.print(
                f"No graph to audit: none has been built at {escape(path)}.", soft_wrap=True
            )
        return

    try:
        store = KGStore(path, read_only=True)
        audit = store.get_audit()
    except Exception as exc:
        console.print(f"[red]Error:[/red] {escape(exc)}", highlight=False, soft_wrap=True)
        raise typer.Exit(1)

    if output == "json":
        typer.echo(json.dumps(audit, indent=2))
    else:
        health = audit.get("store_health", "unknown")
        color = "green" if health == "ok" else "red"
        console.print(f"[{escape(color)}]KG store health:[/{escape(color)}] {escape(health)}")
        console.print(f"  db_path: {escape(audit.get('db_path'))}")
        if "error" in audit:
            console.print(f"  error: {escape(str(audit['error']))}", soft_wrap=True)
        for key, val in audit.items():
            if key.startswith("node_") or key.startswith("edge_"):
                console.print(f"  {escape(key)}: {escape(val)}")
        issues = audit.get("issues", [])
        if issues:
            console.print("\n[yellow]Issues detected:[/yellow]")
            for issue in issues:
                console.print(f"  [yellow]•[/yellow] {escape(issue)}")
        else:
            if health == "ok":
                console.print("\n[green]No issues detected.[/green]")

    # A store that could not be read has no "issues" list, and is not healthy.
    if audit.get("issues") or audit.get("store_health") != "ok":
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# nova kg alias list <canonical>
# ---------------------------------------------------------------------------


@alias_app.command("list")
def kg_alias_list_cmd(
    canonical: Annotated[
        str,
        typer.Argument(help="Canonical entity name to list aliases for."),
    ],
    alias_db: _AliasDBAr = _DEFAULT_ALIAS_DB_PATH,
    output: Annotated[
        str,
        typer.Option("--output", "-o", help="Output format: json|text"),
    ] = "text",
) -> None:
    """List all aliases registered for a canonical entity name.

    Scope: knowledge graph alias table.

    \b
    Examples:
      nova kg alias list "gpt-4o-mini-2024-07-18"
      nova kg alias list "my-agent" --output json
    """
    if output not in ("json", "text"):
        raise typer.BadParameter(f"{output!r} is not one of json, text", param_hint="--output")
    require_sqlite_database(Path(alias_db), what="alias database (--alias-db)")
    from novafabric.kg.alias_resolver import AliasTableResolver

    resolver = AliasTableResolver(db_path=Path(alias_db))
    entries = resolver.list_aliases(canonical)
    resolver.close()

    if output == "json":
        typer.echo(
            json.dumps(
                [e.model_dump(mode="json") for e in entries], indent=2, default=str
            )
        )
        return

    if not entries:
        console.print(
            f"[dim]No aliases registered for canonical name {escape(repr(canonical))}.[/dim]"
        )
        return

    table = Table(title=f"Aliases for {escape(repr(canonical))}")
    table.add_column("Alias")
    table.add_column("Entity Type")
    table.add_column("Confidence", justify="right")
    table.add_column("Source")
    table.add_column("Created At")
    for e in entries:
        table.add_row(
            escape(e.alias),
            escape(e.entity_type),
            f"{e.confidence:.3f}",
            escape(e.source),
            e.created_at.isoformat(),
        )
    console.print(table)


# ---------------------------------------------------------------------------
# nova kg alias register <alias> <canonical> --type model|agent|tool
# ---------------------------------------------------------------------------


def _check_entity_type(value: str) -> str:
    """Refuse a type no lookup asks for: the alias would be stored and never found."""
    from novafabric.kg.alias_resolver import ENTITY_TYPES  # noqa: PLC0415

    if value not in ENTITY_TYPES:
        raise typer.BadParameter(f"{value!r} is not one of {', '.join(ENTITY_TYPES)}")
    return value


@alias_app.command("register")
def kg_alias_register_cmd(
    alias: Annotated[
        str,
        typer.Argument(help="Alias (non-canonical form seen in capsules)."),
    ],
    canonical: Annotated[
        str,
        typer.Argument(help="Canonical entity name to map to."),
    ],
    entity_type: Annotated[
        str,
        typer.Option(
            "--type",
            "-t",
            callback=_check_entity_type,
            help="Entity type: model|agent|tool|endpoint|mcp_server",
        ),
    ] = "model",
    confidence: Annotated[
        float,
        typer.Option(
            "--confidence", "-c", min=0.0, max=1.0, help="Confidence score (0.0–1.0)."
        ),
    ] = 1.0,
    alias_db: _AliasDBAr = _DEFAULT_ALIAS_DB_PATH,
) -> None:
    """Register an alias → canonical entity mapping, replacing the one it had.

    The table is a record you look up: KG ingest does not read it, so node names stay
    as the capsule events give them.

    Scope: knowledge graph alias table.

    \b
    Examples:
      nova kg alias register "gpt-4o-mini" "gpt-4o-mini-2024-07-18" --type model
      nova kg alias register "my-agent" "my-company/my-agent-v2" --type agent
    """
    require_sqlite_database(Path(alias_db), what="alias database (--alias-db)")
    if not alias.strip() or not canonical.strip():
        raise typer.BadParameter("the alias and the canonical name must not be empty")
    from datetime import datetime, timezone

    from novafabric.kg.alias_resolver import AliasEntry, AliasTableResolver

    resolver = AliasTableResolver(db_path=Path(alias_db))
    entry = AliasEntry(
        alias=alias,
        canonical=canonical,
        entity_type=entity_type,
        confidence=confidence,
        source="manual",
        created_at=datetime.now(timezone.utc),
    )
    replaced = resolver.register(entry)
    resolver.close()
    console.print(
        f"[green]Registered:[/green] {escape(repr(alias))} → {escape(repr(canonical))} "
        f"(type={escape(entity_type)}, confidence={confidence:.3f})"
    )
    if replaced is not None and replaced.canonical != canonical:
        typer.echo(
            f"Replaced mapping: {alias!r} → {replaced.canonical!r} "
            f"(source={printable(replaced.source)}, "
            f"registered {replaced.created_at.isoformat(timespec='seconds')})"
        )


# ---------------------------------------------------------------------------
# nova kg entity-queue list
# ---------------------------------------------------------------------------


@queue_app.command("list")
def kg_queue_list_cmd(
    queue_db: _QueueDBAr = _DEFAULT_QUEUE_DB_PATH,
    output: Annotated[
        str,
        typer.Option("--output", "-o", help="Output format: json|text"),
    ] = "text",
) -> None:
    """List all pending items in the Tier-3 entity review queue.

    Scope: knowledge graph review queue.

    \b
    Examples:
      nova kg entity-queue list
      nova kg entity-queue list --output json
    """
    require_choice(output, "--output", ("json", "text"))
    require_sqlite_database(Path(queue_db), what="review queue database (--queue-db)")
    from novafabric.kg.review_queue import HumanReviewQueueWriter

    q = HumanReviewQueueWriter(db_path=Path(queue_db))
    items = q.list_pending()
    q.close()

    if output == "json":
        typer.echo(
            json.dumps(
                [i.model_dump(mode="json") for i in items], indent=2, default=str
            )
        )
        return

    if not items:
        console.print("[dim]No pending entities in the review queue.[/dim]")
        return

    table = Table(title=f"Entity Review Queue ({len(items)} pending)")
    table.add_column("Item ID", style="dim", no_wrap=True)
    table.add_column("Alias")
    table.add_column("Type")
    table.add_column("Suggested Canonical")
    table.add_column("Confidence", justify="right")
    table.add_column("Created At")
    for item in items:
        table.add_row(
            escape(item.item_id),
            escape(item.alias),
            escape(item.entity_type),
            escape(item.suggested_canonical or "—"),
            f"{item.confidence:.3f}",
            item.created_at.isoformat(),
        )
    console.print(table)


def _fail_unresolved(item_id: str) -> NoReturn:
    """The approve or reject changed nothing: say so and exit 1."""
    console.print(
        f"[red]Error:[/red] review item {escape(item_id)} not found or already resolved.",
        highlight=False,
        soft_wrap=True,
    )
    raise typer.Exit(1)


# ---------------------------------------------------------------------------
# nova kg entity-queue approve <item_id> --canonical <name>
# ---------------------------------------------------------------------------


@queue_app.command("approve")
def kg_queue_approve_cmd(
    item_id: Annotated[
        str,
        typer.Argument(help="UUID of the review item to approve."),
    ],
    canonical: Annotated[
        str,
        typer.Option("--canonical", "-c", help="Canonical name to assign."),
    ],
    resolved_by: Annotated[
        str,
        typer.Option("--by", help="Reviewer identifier (name or user ID)."),
    ] = "cli",
    queue_db: _QueueDBAr = _DEFAULT_QUEUE_DB_PATH,
) -> None:
    """Approve a review item and assign its canonical entity name.

    Scope: knowledge graph review queue.

    \b
    Examples:
      nova kg entity-queue approve <item-id> --canonical "gpt-4o-mini-2024-07-18"
      nova kg entity-queue approve <item-id> --canonical "my-agent" --by alice
    """
    require_sqlite_database(Path(queue_db), what="review queue database (--queue-db)")
    from novafabric.kg.review_queue import HumanReviewQueueWriter

    q = HumanReviewQueueWriter(db_path=Path(queue_db))
    changed = q.approve(item_id, canonical=canonical, resolved_by=resolved_by)
    q.close()
    if not changed:
        _fail_unresolved(item_id)
    console.print(
        f"[green]Approved:[/green] {escape(item_id)} → canonical={escape(repr(canonical))} "
        f"(resolved_by={escape(repr(resolved_by))})"
    )


# ---------------------------------------------------------------------------
# nova kg entity-queue reject <item_id>
# ---------------------------------------------------------------------------


@queue_app.command("reject")
def kg_queue_reject_cmd(
    item_id: Annotated[
        str,
        typer.Argument(help="UUID of the review item to reject."),
    ],
    resolved_by: Annotated[
        str,
        typer.Option("--by", help="Reviewer identifier (name or user ID)."),
    ] = "cli",
    queue_db: _QueueDBAr = _DEFAULT_QUEUE_DB_PATH,
) -> None:
    """Reject a review item without assigning a canonical name.

    Scope: knowledge graph review queue.

    \b
    Examples:
      nova kg entity-queue reject <item-id>
      nova kg entity-queue reject <item-id> --by alice
    """
    require_sqlite_database(Path(queue_db), what="review queue database (--queue-db)")
    from novafabric.kg.review_queue import HumanReviewQueueWriter

    q = HumanReviewQueueWriter(db_path=Path(queue_db))
    changed = q.reject(item_id, resolved_by=resolved_by)
    q.close()
    if not changed:
        _fail_unresolved(item_id)
    console.print(
        f"[yellow]Rejected:[/yellow] {escape(item_id)} (resolved_by={escape(repr(resolved_by))})"
    )


# ---------------------------------------------------------------------------
# nova kg entity-queue stats
# ---------------------------------------------------------------------------


@queue_app.command("stats")
def kg_queue_stats_cmd(
    queue_db: _QueueDBAr = _DEFAULT_QUEUE_DB_PATH,
    output: Annotated[
        str,
        typer.Option("--output", "-o", help="Output format: json|text"),
    ] = "text",
) -> None:
    """Show pending/approved/rejected counts for the entity review queue.

    Scope: knowledge graph review queue.

    \b
    Examples:
      nova kg entity-queue stats
      nova kg entity-queue stats --output json
    """
    require_choice(output, "--output", ("json", "text"))
    require_sqlite_database(Path(queue_db), what="review queue database (--queue-db)")
    from novafabric.kg.review_queue import HumanReviewQueueWriter

    q = HumanReviewQueueWriter(db_path=Path(queue_db))
    s = q.stats()
    q.close()

    if output == "json":
        typer.echo(json.dumps(s, indent=2))
        return

    console.print(
        f"[bold]Entity Review Queue Stats[/bold]\n"
        f"  pending:  [cyan]{escape(s['pending'])}[/cyan]\n"
        f"  approved: [green]{escape(s['approved'])}[/green]\n"
        f"  rejected: [red]{escape(s['rejected'])}[/red]"
    )


# ---------------------------------------------------------------------------
# nova kg build-provenance (SPKG P1, ADR-0111 — experimental)
# ---------------------------------------------------------------------------


def _require_lineage_capsule(
    capsule_dir: Path, command: str, *, manifest_optional: bool = False
) -> None:
    """Exit 2 instead of reporting "0 triples" or "no edges" about nothing."""
    if not capsule_dir.is_dir():
        typer.echo(f"error: not a capsule directory: {capsule_dir}", err=True)
        raise typer.Exit(code=2)
    require_readable_capsule(
        capsule_dir,
        command,
        code=2,
        records=("lineage.jsonl",),
        manifest_optional=manifest_optional,
    )


def _capsule_dir_or_run(ref: str) -> Path:
    """The folder *ref* names as typed, else the capsule of the run id *ref*; exit 2 if none."""
    path = Path(ref)
    # Whatever is on disk here (a bare folder, a file, a dangling link) is what the
    # user named, and a value that is not one safe name is a path: neither is looked up.
    if os.path.lexists(path) or not is_safe_path_segment(ref):
        return path
    try:
        return resolve_capsule_ref(ref)
    except CapsuleRefError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from None


@kg_app.command("build-provenance")
def kg_build_provenance_cmd(
    capsule_dir: Annotated[
        Path,
        typer.Argument(help="Path to a capsule directory (reads its lineage.jsonl)."),
    ],
    output: Annotated[
        Optional[Path],
        typer.Option("--output", "-o", help="Write the RDF graph here (default: stdout)."),
    ] = None,
    rdf_format: Annotated[
        str,
        typer.Option("--format", help="RDF serialization: turtle | nt | json-ld."),
    ] = "turtle",
    validate: Annotated[
        bool,
        typer.Option(
            "--validate/--no-validate",
            help="SHACL-validate the graph (ADR-0111 R11); exit 1 if invalid facts are found.",
        ),
    ] = True,
) -> None:
    """Build the SPKG PROV-O provenance graph for a capsule (experimental, ADR-0111).

    Maps the capsule's ``lineage.jsonl`` to W3C PROV-O RDF and, by default, SHACL-validates
    it (R11: invalid facts are rejected). Requires ``novafabric\\[spkg]`` (rdflib + pyshacl).

    Scope: single capsule.

    \b
    Examples:
      nova kg build-provenance path/to/capsule/
      nova kg build-provenance path/to/capsule/ -o prov.ttl --format turtle
      nova kg build-provenance path/to/capsule/ --no-validate
    """
    _require_lineage_capsule(capsule_dir, "nova kg build-provenance")
    try:
        from novafabric.kg.spkg.provo_mapping import (
            capsule_lineage_to_provo,
            validate_provo,
        )
    except ImportError as exc:
        console.print(
            f"[red]Error:[/red] {escape(exc)} — install the SPKG extra: "
            f"{escape(install_command('spkg'))}",
            highlight=False,
        )
        raise typer.Exit(1)

    graph = capsule_lineage_to_provo(capsule_dir)
    triple_count = len(graph)

    if validate:
        conforms, report = validate_provo(graph)
        if not conforms:
            console.print(
                f"[red]✗[/red] SHACL validation failed for {escape(capsule_dir.name)} "
                f"({escape(triple_count)} triples):",
                highlight=False,
            )
            console.print(report, highlight=False, markup=False)
            raise typer.Exit(1)
        console.print(
            f"[green]✓[/green] SHACL-valid: {escape(triple_count)} PROV-O triples "
            f"from {escape(capsule_dir.name)}"
        )

    from rdflib.plugin import PluginException

    try:
        serialized = graph.serialize(format=rdf_format)
    except PluginException:
        raise typer.BadParameter(
            f"{rdf_format!r} is not an RDF serialization; use turtle, nt or json-ld",
            param_hint="'--format'",
        ) from None
    if output is not None:
        output.write_text(serialized, encoding="utf-8")
        console.print(f"[green]✓[/green] provenance graph written: {escape(output)}")
    else:
        typer.echo(serialized)


# ---------------------------------------------------------------------------
# nova kg build (SPKG P1, ADR-0111 — experimental)
# ---------------------------------------------------------------------------

_DEFAULT_SPKG_PATH = ".nova/kg/spkg.kuzu"


@kg_app.command("build")
def kg_build_cmd(
    capsule_dir: Annotated[
        Path,
        typer.Argument(
            exists=True,
            file_okay=False,
            help="Path to a capsule directory (reads its lineage.jsonl).",
        ),
    ],
    path: Annotated[
        str,
        typer.Option(
            "--path",
            envvar="NOVA_SPKG_PATH",
            help="KùzuDB path for the SPKG operational graph (separate from the Capsule KG).",
        ),
    ] = _DEFAULT_SPKG_PATH,
    validate: Annotated[
        bool,
        typer.Option(
            "--validate/--no-validate",
            help="SHACL-gate the canonical layer before writing the LPG (ADR-0111 R11).",
        ),
    ] = True,
) -> None:
    """Build the SPKG for a capsule: canonical PROV-O (SHACL-gated) + operational LPG.

    The canonical RDF layer is validated first (R11) — on failure nothing is written to the
    operational KùzuDB store; then the LPG is (re)built from the same capsule (R4: the LPG
    holds no state not derivable from the capsule). Requires ``novafabric\\[spkg]``.

    Scope: single capsule.

    \b
    Examples:
      nova kg build path/to/capsule/
      nova kg build path/to/capsule/ --path .nova/kg/spkg.kuzu
      nova kg build path/to/capsule/ --no-validate
    """
    require_local_path(path, "--path")
    _require_lineage_capsule(capsule_dir, "nova kg build")
    try:
        from novafabric.kg.spkg.build import SpkgValidationError, build_spkg
        from novafabric.kg.spkg.graph_store import SpkgGraphStore
    except ImportError as exc:
        console.print(
            f"[red]Error:[/red] {escape(exc)} — install the SPKG extra: "
            f"{escape(install_command('spkg'))}",
            highlight=False,
        )
        raise typer.Exit(1)

    try:
        store = SpkgGraphStore(path)
    except ImportError as exc:  # kuzu is imported here, not with the module above
        console.print(f"[red]Error:[/red] {escape(exc)}", highlight=False, soft_wrap=True)
        raise typer.Exit(1)
    except RuntimeError as exc:  # kuzu: a folder, or a file that is not its database
        console.print(
            f"[red]Error:[/red] cannot open the graph store {escape(path)}: {escape(exc)}",
            highlight=False,
            soft_wrap=True,
        )
        raise typer.Exit(1) from None
    try:
        result = build_spkg(capsule_dir, store, validate=validate)
    except SpkgValidationError as exc:
        console.print(f"[red]✗[/red] {escape(exc)}", highlight=False, soft_wrap=True)
        raise typer.Exit(1)
    finally:
        store.close()

    gate = "SHACL-valid" if result.validated else "unvalidated"
    console.print(
        f"[green]✓[/green] SPKG built from {escape(capsule_dir.name)} ({escape(gate)}): "
        f"{escape(result.triples)} PROV-O triples · {escape(result.edges_ingested)} LPG edges "
        f"→ {escape(path)}"
    )


# ---------------------------------------------------------------------------
# nova kg detect (SPKG P1, ADR-0111 SP-2 baseline — experimental)
# ---------------------------------------------------------------------------


@kg_app.command("detect")
def kg_detect_cmd(
    capsule_dir: Annotated[
        str,
        typer.Argument(
            help="Capsule directory, or a run id, to score for anomalous lineage edges."
        ),
    ],
    baseline: Annotated[
        list[str],
        typer.Option(
            "--baseline",
            help="Capsule dir(s) or run id(s) to learn 'normal' from (repeatable). "
            "Default: self-baseline on the target capsule.",
        ),
    ] = [],
    top: Annotated[
        int,
        typer.Option("--top", "-k", min=0, help="Number of most-anomalous edges to report."),
    ] = 5,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit schema-valid AnomalyFinding records instead of a table."),
    ] = False,
    output: Annotated[
        Optional[Path],
        typer.Option("--output", "-o", help="Write findings JSON here (with --json)."),
    ] = None,
) -> None:
    """Rank the most anomalous lineage edges in a capsule (unsupervised, no labels).

    A Tier-A structural outlier detector learns the fleet's own edge distribution (from
    ``--baseline`` capsules, or the target itself) and flags edges with high combined
    surprisal. Every reported edge carries a MITRE ATT&CK technique (ADR-0111 R2 — no bare
    score). This is the dependency-free SP-2 baseline; the PyGOD/TGN GNN detector is a later,
    resource-gated upgrade. **Needs no optional extra.**

    Scope: single capsule (optionally baselined on a corpus).

    \b
    Examples:
      nova kg detect path/to/capsule/
      nova kg detect <run-id> --top 10
      nova kg detect path/to/capsule/ --baseline normal1/ --baseline normal2/ -k 10
      nova kg detect path/to/capsule/ --json -o findings.json
    """
    target = _capsule_dir_or_run(capsule_dir)
    baselines = [_capsule_dir_or_run(ref) for ref in baseline]
    for directory in (target, *baselines):
        # A bare directory has its own answer here ("No lineage edges").
        _require_lineage_capsule(directory, "nova kg detect", manifest_optional=True)
    from novafabric.kg.spkg.detect import StructuralAnomalyDetector, to_findings
    from novafabric.kg.spkg.provo_mapping import read_lineage_edges

    target_edges = read_lineage_edges(target)
    if not target_edges:
        console.print(f"[yellow]No lineage edges in {escape(target.name)}.[/yellow]")
        return

    fit_edges: list[dict[str, Any]] = []
    for b in baselines:
        fit_edges.extend(read_lineage_edges(b))
    if not fit_edges:
        fit_edges = target_edges  # self-baseline

    from novafabric.lineage._types import endpoint_ref

    detector = StructuralAnomalyDetector().fit(fit_edges)
    scored = detector.top_k(target_edges, k=top)

    if as_json:
        findings = to_findings(scored)
        text = json.dumps(findings, indent=2)
        if output is not None:
            output.write_text(text + "\n", encoding="utf-8")
            console.print(f"[green]✓[/green] {len(findings)} findings written: {escape(output)}")
        else:
            typer.echo(text)
        return

    baseline_note = (
        f"{len(fit_edges)} baseline edges" if baseline else "self-baseline"
    )
    table = Table(
        title=f"SPKG anomaly scan — {escape(target.name)} (top {len(scored)}, {baseline_note})"
    )
    table.add_column("#", justify="right")
    table.add_column("score", justify="right")
    table.add_column("edge_type")
    table.add_column("source → target")
    table.add_column("ATT&CK")
    for i, se in enumerate(scored, 1):
        src = se.edge.get("source", {}) or {}
        tgt = se.edge.get("target", {}) or {}
        edge_flow = f"{endpoint_ref(src)} → {endpoint_ref(tgt)}"
        technique = to_findings([se])[0]["explanation"]["attack_technique_id"]
        table.add_row(
            str(i),
            f"{se.score:.3f}",
            escape(str(se.edge.get("edge_type", ""))),
            escape(edge_flow),
            technique,
        )
    console.print(table)


# ---------------------------------------------------------------------------
# nova kg attack-path / blast-radius (SPKG UC2/UC3, ADR-0111 — experimental)
# ---------------------------------------------------------------------------


def _parse_entity(spec: str) -> tuple[str, str]:
    """Parse a ``kind:ref`` entity spec (ref may itself contain ':')."""
    if ":" not in spec:
        console.print(
            f"[red]Error:[/red] entity must be 'kind:ref' (got {escape(repr(spec))}), "
            "e.g. run:my-run or model:gpt-4o",
            highlight=False,
        )
        raise typer.Exit(2)
    kind, ref = spec.split(":", 1)
    return kind, ref


def _spkg_query_edges(capsule_dir: Path, command: str) -> list[dict[str, Any]]:
    """The lineage edges an ``attack-path`` or ``blast-radius`` query runs over."""
    # A mistyped path must not read as "no path" or "no blast radius".
    _require_lineage_capsule(capsule_dir, command, manifest_optional=True)
    from novafabric.kg.spkg.provo_mapping import read_lineage_edges

    return read_lineage_edges(capsule_dir)


def _spkg_unknown_entities(
    edges: list[dict[str, Any]], entities: list[tuple[str, str]], capsule_dir: Path
) -> bool:
    """Say which *entities* (spec, node id) the lineage does not name; True if any."""
    from novafabric.kg.spkg.graph_store import entity_ids

    if not edges:
        console.print(
            f"[yellow]No lineage edges in {escape(capsule_dir.name)}.[/yellow]",
            highlight=False,
        )
        return True
    known = entity_ids(edges)
    unknown = [spec for spec, node_id in entities if node_id not in known]
    for spec in unknown:
        console.print(
            f"[yellow]![/yellow] {escape(spec)} is not in this capsule's lineage.",
            highlight=False,
        )
    return bool(unknown)


def _spkg_store(edges: list[dict[str, Any]]) -> SpkgGraphStore:
    """Build a throwaway in-process SPKG LPG from lineage edges."""
    try:
        from novafabric.kg.spkg.graph_store import SpkgGraphStore
    except ImportError as exc:
        console.print(
            f"[red]Error:[/red] {escape(exc)} — install the SPKG extra: "
            f"{escape(install_command('spkg'))}",
            highlight=False,
        )
        raise typer.Exit(1)
    store = SpkgGraphStore()
    store.ingest_edges(edges)
    return store


@kg_app.command("attack-path")
def kg_attack_path_cmd(
    capsule_dir: Annotated[
        str,
        typer.Argument(
            help="Capsule directory, or a run id (its lineage builds the SPKG graph)."
        ),
    ],
    from_entity: Annotated[
        str, typer.Option("--from", help="Source entity as 'kind:ref', e.g. run:attacker.")
    ],
    to_entity: Annotated[
        str, typer.Option("--to", help="Target entity as 'kind:ref', e.g. dataset:secrets.")
    ],
    max_depth: Annotated[
        int,
        typer.Option("--max-depth", min=1, max=30, help="Maximum path length to search."),
    ] = 6,
) -> None:
    """Shortest attack path between two entities in the SPKG (UC2 lateral-movement).

    Builds the operational graph from the capsule's lineage, then runs a bounded
    shortest-path query. Exit 0 whether or not a path exists (informational).

    \b
    Examples:
      nova kg attack-path capsule/ --from run:attacker --to dataset:aws_credentials
      nova kg attack-path <run-id> --from agent:a1 --to artifact:report.md --max-depth 4
    """
    from novafabric.lineage._types import node_id_for

    s_kind, s_ref = _parse_entity(from_entity)
    t_kind, t_ref = _parse_entity(to_entity)
    source_id, target_id = node_id_for(s_kind, s_ref), node_id_for(t_kind, t_ref)
    directory = _capsule_dir_or_run(capsule_dir)
    edges = _spkg_query_edges(directory, "nova kg attack-path")
    if _spkg_unknown_entities(
        edges, [(from_entity, source_id), (to_entity, target_id)], directory
    ):
        return
    store = _spkg_store(edges)
    try:
        hops = store.attack_path(source_id, target_id, max_depth=max_depth)
    finally:
        store.close()

    if hops is None:
        console.print(
            f"[green]✓[/green] No attack path {escape(from_entity)} → {escape(to_entity)} "
            f"within {escape(max_depth)} hops.",
            highlight=False,
        )
    else:
        console.print(
            f"[yellow]⚠ Attack path found:[/yellow] {escape(from_entity)} → {escape(to_entity)} "
            f"in [bold]{escape(hops)}[/bold] hop(s).",
            highlight=False,
        )


@kg_app.command("blast-radius")
def kg_blast_radius_cmd(
    capsule_dir: Annotated[
        str,
        typer.Argument(
            help="Capsule directory, or a run id (its lineage builds the SPKG graph)."
        ),
    ],
    entity: Annotated[
        str, typer.Option("--entity", help="Entity as 'kind:ref', e.g. model:gpt-4o.")
    ],
    upstream: Annotated[
        bool,
        typer.Option(
            "--upstream/--downstream",
            help="--downstream (default) follows lineage edges forward, --upstream backward. "
            "On captured lineage, --upstream lists what depends on the entity (its blast "
            "radius) and --downstream what it depends on.",
        ),
    ] = False,
    max_depth: Annotated[
        int, typer.Option("--max-depth", min=1, max=30, help="Maximum traversal depth.")
    ] = 6,
) -> None:
    """Impact/blast-radius of an entity across the SPKG (UC3 supply-chain propagation).

    Each edge is followed as recorded. Captured edges point from the dependent side to what
    it depends on (run -> asset, artifact -> run, replay -> original), so ``--upstream`` lists
    what a poisoned asset reached, and ``--downstream`` (default) where an artifact comes from.

    \b
    Examples:
      nova kg blast-radius capsule/ --entity asset:local:my-model@1 --upstream
      nova kg blast-radius <run-id> --entity artifact:artifact:<run-id>:report.md
    """
    from novafabric.lineage._types import node_id_for

    kind, ref = _parse_entity(entity)
    node_id = node_id_for(kind, ref)
    directory = _capsule_dir_or_run(capsule_dir)
    edges = _spkg_query_edges(directory, "nova kg blast-radius")
    if _spkg_unknown_entities(edges, [(entity, node_id)], directory):
        return
    store = _spkg_store(edges)
    try:
        affected = (
            store.ancestors(node_id, max_depth)
            if upstream
            else store.descendants(node_id, max_depth)
        )
    finally:
        store.close()

    from novafabric.kg.spkg.graph_store import cut_by_depth

    if cut_by_depth(edges, {node_id, *(row[0] for row in affected)}, upstream=upstream):
        typer.echo(
            f"Warning: partial result, there are more nodes beyond depth {max_depth} "
            "(raise --max-depth).",
            err=True,
        )
    direction = "upstream" if upstream else "downstream"
    if not affected:
        console.print(
            f"[green]✓[/green] Nothing {escape(direction)} of {escape(entity)} within "
            f"{escape(max_depth)} hops.",
            highlight=False,
        )
        return
    table = Table(
        title=(
            f"SPKG {direction} of {escape(entity)} "
            f"(≤{max_depth} hops, {len(affected)} entities)"
        )
    )
    table.add_column("kind")
    table.add_column("ref")
    for _nid, k, r in sorted(affected, key=lambda x: (x[1], x[2])):
        table.add_row(escape(k), escape(r))
    console.print(table)
