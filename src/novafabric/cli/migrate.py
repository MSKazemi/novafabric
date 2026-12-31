"""CLI command: ``nova migrate-to-postgres``.

One-time, idempotent migration from a local SQLite database to Postgres.

Exit codes
----------
0 — success (all row counts verified)
1 — verification failure (Postgres row count lower than SQLite, or a source row
    not in Postgres under its primary key)
2 — connection / import error, a source that cannot be read, a --log that cannot be
    written, or a write Postgres refused (rolled back)
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric import _paths as _nf_paths
from novafabric._dsn import redact_dsn
from novafabric.cli._markup import safe
from novafabric.cli._path_arg import require_local_path, require_writable_file
from novafabric.storage._migration import _TABLE_ORDER, MigrationSummary, run_migration

console = Console(emoji=False)


def migrate_to_postgres_cmd(
    source: Annotated[
        Optional[Path],
        typer.Option(
            "--source",
            help=(
                "Path to the source SQLite database (default: the registry every "
                "command uses — $NOVAFABRIC_DB_PATH, else $NOVAFABRIC_HOME/registry.db)."
            ),
            show_default=False,
        ),
    ] = None,
    target: Annotated[
        Optional[str],
        typer.Option(
            "--target",
            help="Postgres DSN (e.g. postgresql://user:pass@host/db). "
            "Overrides NOVAFABRIC_POSTGRES_DSN.",
            show_default=False,
            envvar="NOVAFABRIC_POSTGRES_DSN",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Print what would be migrated without writing to Postgres.",
        ),
    ] = False,
    log: Annotated[
        Optional[Path],
        typer.Option(
            "--log",
            help="Optional path for a JSONL migration log (one record per table).",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Migrate a local SQLite registry to Postgres.

    One-time, idempotent migration. Requires the 'novafabric\\[server]' extra
    and a target Postgres DSN: --target, or NOVAFABRIC_POSTGRES_DSN.

    Scope: registry-wide.

    \b
    Examples:
      nova migrate-to-postgres --target postgresql://user:pass@localhost/nova
      NOVAFABRIC_POSTGRES_DSN=postgresql://user:pass@localhost/nova nova migrate-to-postgres
    """
    require_local_path(source, "--source")
    require_local_path(log, "--log")
    if not dry_run and not target:
        console.print(
            "[red]Error:[/red] --target <postgres-dsn> is required "
            "(or set NOVAFABRIC_POSTGRES_DSN)."
        )
        raise typer.Exit(code=2)

    # Resolved per run, never at import: the env of the importing process is not
    # the env of the command (review cli-b-11).
    source = source if source is not None else _nf_paths.registry_db_path()
    if not source.exists():
        console.print(
            f"[red]Error:[/red] Source database not found: {safe(source)}", soft_wrap=True
        )
        raise typer.Exit(code=2)

    if (problem := _source_problem(source)) is not None:
        console.print(f"[red]Error:[/red] {safe(problem)}", soft_wrap=True)
        raise typer.Exit(code=2)

    # Written last, and appended to: naming the source would damage the source.
    require_writable_file(log, "--log", source=source)

    if dry_run:
        console.print(
            f"[bold]Dry run[/bold] — reading from [cyan]{safe(source)}[/cyan] "
            "(no writes to Postgres)"
        )
    else:
        console.print(
            f"[bold]Migrating[/bold] [cyan]{safe(source)}[/cyan] → "
            f"[cyan]{safe(_redact_dsn(target or ''))}[/cyan]"
        )

    try:
        summary = run_migration(
            source=source,
            target_dsn=target or "",
            dry_run=dry_run,
            log_path=log,
        )
    except ConnectionError as exc:
        console.print(f"[red]Connection error:[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=2) from exc
    except RuntimeError as exc:
        console.print(f"[red]Error:[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=2) from exc

    _print_summary(summary)

    if log is not None:
        console.print(f"\n[dim]Migration log written to:[/dim] {safe(log)}", soft_wrap=True)

    raise typer.Exit(code=summary.exit_code())


def _source_problem(source: Path) -> str | None:
    """Why *source* cannot be migrated, read-only; None when it holds a registry table."""
    if not source.is_file():
        return f"Source database is not a file: {source}"
    try:
        with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
    except sqlite3.Error as exc:
        return f"Source database cannot be read: {source} ({exc})"
    if not tables:
        return f"Source database holds no tables, so there is nothing to migrate: {source}"
    if tables.isdisjoint(_TABLE_ORDER):
        return (
            f"Source database holds no registry table ({', '.join(_TABLE_ORDER)}), "
            f"so there is nothing to migrate: {source}"
        )
    return None


# ── Formatting helpers ────────────────────────────────────────────────────────


def _redact_dsn(dsn: str) -> str:
    """``host/dbname`` for display — never a user or password (review storage-backup-10)."""
    return redact_dsn(dsn)


def _print_summary(summary: MigrationSummary) -> None:
    console.print()

    # Per-table row counts
    tbl = Table(show_header=True, header_style="bold")
    tbl.add_column("Table")
    tbl.add_column("SQLite rows", justify="right")
    if not summary.dry_run:
        tbl.add_column("Written", justify="right")
        tbl.add_column("Postgres total", justify="right")

    for result in summary.table_results:
        sqlite_rows = str(summary.sqlite_counts.get(result.table, result.rows_read))
        if summary.dry_run:
            tbl.add_row(result.table, sqlite_rows)
        else:
            pg_total = str(summary.postgres_counts.get(result.table, "—"))
            tbl.add_row(
                result.table,
                sqlite_rows,
                str(result.rows_written),
                pg_total,
            )

    console.print(tbl)

    if summary.not_migrated:
        left = ", ".join(f"{t} ({n} rows)" for t, n in summary.not_migrated.items())
        console.print(
            f"\n[red]✗ Tables not migrated:[/red] {safe(left)}. They have no Postgres "
            "counterpart in this migration, so their rows would be lost — "
            "the migration is not complete (exit 1).",
            soft_wrap=True,
        )

    if summary.dry_run:
        console.print(
            "\n[yellow]Dry run complete.[/yellow] "
            "Re-run without --dry-run to write."
        )
        return

    console.print()
    if summary.verification_passed:
        console.print("[bold green]PASS[/bold green] — row counts verified.")
    elif summary.not_landed:
        lost = ", ".join(f"{t} ({n} rows)" for t, n in summary.not_landed.items())
        console.print(
            f"[bold red]FAIL[/bold red] — source rows not in Postgres: {safe(lost)}. Each "
            "collided with a different Postgres row, so the insert skipped it: for "
            "assets, the same name and version under another id; for "
            "asset_status_history, a row of another registry under the same id.",
            soft_wrap=True,
        )
        _print_mismatch_detail(summary)
    else:
        console.print(
            "[bold red]FAIL[/bold red] — row count mismatch. "
            "Postgres has fewer rows than SQLite for one or more tables."
        )
        _print_mismatch_detail(summary)


def _print_mismatch_detail(summary: MigrationSummary) -> None:
    for table, sqlite_count in summary.sqlite_counts.items():
        pg_count = summary.postgres_counts.get(table, 0)
        if pg_count < sqlite_count:
            console.print(
                f"  [red]{safe(table)}[/red]: SQLite={safe(sqlite_count)} "
                f"Postgres={safe(pg_count)}"
            )
