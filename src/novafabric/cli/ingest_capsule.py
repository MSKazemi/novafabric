"""`nova ingest-capsule` — populate runs_cache from one or all capsules.

Modes:
  nova ingest-capsule <run_id>   — single targeted ingest (by run_id or path)
  nova ingest-capsule --all      — re-index every capsule in capsule-dir
  nova ingest-capsule --watch    — foreground watcher loop (Ctrl+C to stop)
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric._paths import default_capsule_dir, registry_db_path
from novafabric._safe_path import is_safe_path_segment
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_local_path

console = Console(emoji=False)
app = typer.Typer(add_completion=False, invoke_without_command=True)


@app.command()
def ingest_capsule_cmd(
    run_id: Annotated[
        Optional[str],
        typer.Argument(
            help="Run ID to ingest, or the path to a capsule (required unless --all or --watch)"
        ),
    ] = None,
    all_capsules: Annotated[
        bool,
        typer.Option("--all", help="Re-index all capsules in capsule-dir"),
    ] = False,
    watch: Annotated[
        bool,
        typer.Option("--watch", help="Run foreground watcher loop (Ctrl+C to stop)"),
    ] = False,
    interval: Annotated[
        Optional[float],
        typer.Option(
            "--interval",
            help=(
                "Watcher poll interval in seconds (--watch only). "
                "Default: NOVA_WATCHER_INTERVAL, else 2.0."
            ),
        ),
    ] = None,
    backend: Annotated[
        Optional[str],
        typer.Option(
            "--backend",
            help=(
                "Backend: auto, polling, watchdog. "
                "Default: NOVA_WATCHER_BACKEND, else auto. Unknown values are refused."
            ),
        ),
    ] = None,
    capsule_dir: Annotated[
        Optional[Path],
        typer.Option("--capsule-dir", help="Override NOVAFABRIC_CAPSULE_DIR"),
    ] = None,
    db_path: Annotated[
        Optional[Path],
        typer.Option("--db-path", help="Override NOVAFABRIC_DB_PATH"),
    ] = None,
) -> None:
    """Index capsule files into the runs metadata store.

    Three modes:
      Single run   nova ingest-capsule <run-id-or-path>
      All capsules nova ingest-capsule --all
      Watch mode   nova ingest-capsule --watch  (foreground, Ctrl+C to stop)

    Scope: one capsule, all capsules, or continuous (watch mode).

    \b
    Examples:
      # Ingest a single capsule by run ID
      nova ingest-capsule 01HX...

      # Re-index all capsules in the default capsule directory
      nova ingest-capsule --all

      # Watch for new capsules and ingest them automatically
      nova ingest-capsule --watch --interval 5
    """
    require_local_path(capsule_dir, "--capsule-dir")
    require_local_path(db_path, "--db-path")
    from novafabric.serve.capsule_watcher import (  # noqa: PLC0415
        CapsuleWatcher,
        WatcherConfigError,
    )

    resolved_dir = (capsule_dir or default_capsule_dir()).resolve()
    resolved_db = db_path or registry_db_path()

    if not resolved_dir.exists():
        console.print(
            f"[yellow]warning:[/yellow] capsule dir does not exist: {escape(resolved_dir)}"
        )
        # Only --all has nothing left to do (0 capsules, exit 0). A single
        # RUN_ID still resolves below: an absolute capsule path is ingested,
        # a bare id is "not found" (exit 1), and a missing RUN_ID is a usage
        # error (exit 1) — never a silent exit 0 that indexed nothing.
        if all_capsules and not watch:
            raise typer.Exit(code=0)

    try:
        watcher = CapsuleWatcher(
            resolved_dir, db_path=resolved_db, interval=interval, backend=backend
        )
    except WatcherConfigError as exc:
        console.print(f"[red]error:[/red] {escape(exc)}")
        raise typer.Exit(code=2) from None

    # ── --watch mode ─────────────────────────────────────────────────────
    if watch:
        from datetime import datetime  # noqa: PLC0415

        from novafabric.registry.runs_cache import query_runs  # noqa: PLC0415
        from novafabric.registry.store import get_connection, init_schema  # noqa: PLC0415

        console.print(
            f"watching [bold]{escape(resolved_dir)}[/bold]  "
            f"[dim]\\[backend: {escape(watcher.backend_name())}, interval: "
            f"{escape(watcher.interval)} s][/dim]"
        )
        console.print("[dim]Press Ctrl+C to stop.[/dim]\n")

        _conn = get_connection(resolved_db)
        init_schema(_conn)
        _prev_ids: set[str] = {
            r["run_id"] for r in query_runs(_conn, limit=100_000)[0]
            if r.get("run_id")
        }
        _conn.close()

        try:
            while True:
                n = watcher.poll_once()
                if n > 0:
                    _conn = get_connection(resolved_db)
                    init_schema(_conn)
                    _rows, _ = query_runs(_conn, limit=100_000)
                    _conn.close()
                    _ts = datetime.now().strftime("%H:%M:%S")
                    _new_ids = {r["run_id"] for r in _rows if r.get("run_id")} - _prev_ids
                    for _row in _rows:
                        if _row.get("run_id") in _new_ids:
                            console.print(
                                f"[dim]{escape(_ts)}[/dim]  indexed  "
                                f"run_id=[bold]{escape(_row['run_id'])}[/bold]  [new]"
                            )
                    _prev_ids |= _new_ids
                time.sleep(watcher.interval)
        except KeyboardInterrupt:
            pass
        console.print("\nstopped.")
        return

    # ── --all mode ────────────────────────────────────────────────────────
    if all_capsules:
        console.print(f"scanning [bold]{escape(resolved_dir)}[/bold] ...")
        n = watcher.ingest_all()
        console.print(f"indexed [bold]{escape(n)}[/bold] capsule(s)")
        return

    # ── single ingest ─────────────────────────────────────────────────────
    if run_id is None:
        console.print("[red]error:[/red] provide a RUN_ID, --all, or --watch")
        raise typer.Exit(code=1)

    from novafabric.registry.runs_cache import RunIdConflictError  # noqa: PLC0415

    try:
        # The watcher joins a relative value to the store, where "./<id>" is the capsule <id>.
        target = run_id if is_safe_path_segment(run_id) else str(Path(run_id).absolute())
        found, is_new = watcher.ingest_one(target)
    except RunIdConflictError as exc:
        console.print(f"[red]refused:[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=1) from None
    if not found:
        where = f"for run_id={run_id!r} in {resolved_dir}" if target == run_id else f"at {target}"
        console.print(f"[red]not found:[/red] no capsule {escape(where)}")
        raise typer.Exit(code=1)

    label = r"\[new]" if is_new else r"\[updated]"
    console.print(
        f"indexed  run_id=[bold]{escape(run_id)}[/bold]  "
        f"capsule={escape(resolved_dir / target)}  {escape(label)}"
    )
