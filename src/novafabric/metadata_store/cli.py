"""CLI commands for the NovaFabric MetadataStore tier.

Commands exposed here are mounted under the ``nova db`` sub-app in main.py:

  nova db migrate-to-postgres   — idempotent SQLite → Postgres row migration
  nova db upgrade               — run ``alembic upgrade head`` for the active backend

Exit codes
----------
0 — success
1 — row-count verification failure, or a row Postgres refused
2 — connection / import / configuration error
"""
from __future__ import annotations

import contextlib
import json
import os
import random
import sqlite3
from pathlib import Path
from typing import Annotated, Any, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric import _paths as _nf_paths
from novafabric._dsn import connect_bounds, redact_dsn
from novafabric._sqlite_util import (
    DatabaseUnusableError,
    connect_sqlite,
    naming_database,
    refuse_database_in_sealed_capsule,
)
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.cli._extras import rich_install_command
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_local_path, require_writable_file
from novafabric.metadata_store._keyset import utc_if_naive
from novafabric.metadata_store._signature_key import PG_KEY_BY_TENANT
from novafabric.storage._migration import postgres_problem, source_read_problem

console = Console(emoji=False)

# ---------------------------------------------------------------------------
# Typer sub-app (mounted as `nova db` in main.py)
# ---------------------------------------------------------------------------

metadata_db_app = typer.Typer(
    name="db",
    help="MetadataStore management commands (migrate, upgrade, health).",
    no_args_is_help=True,
)

# Tables migrated by the tool.  Order matters for potential FK constraints.
_TABLES = ("runs", "capsules", "signatures", "retention_policies")


# ---------------------------------------------------------------------------
# migrate-to-postgres
# ---------------------------------------------------------------------------


@metadata_db_app.command("migrate-to-postgres")
def migrate_to_postgres_cmd(
    source: Annotated[
        Path,
        typer.Option(
            "--source",
            help="Path to the source SQLite metadata.db file (must exist).",
            show_default=False,
        ),
    ],
    target: Annotated[
        str,
        typer.Option(
            "--target",
            help="Postgres DSN (e.g. postgresql://user:pass@host/db).",
            show_default=False,
        ),
    ],
    batch_size: Annotated[
        int,
        typer.Option(
            "--batch-size",
            min=1,
            help="Number of rows per INSERT batch.",
        ),
    ] = 1000,
    report: Annotated[
        Optional[Path],
        typer.Option(
            "--report",
            help="Write a JSON migration report to this path.",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Idempotent migration of MetadataStore tables from SQLite to Postgres.

    The source SQLite file is never changed.  Running the command multiple
    times is safe: a row Postgres already holds is skipped, and a run it holds
    under another start time is not added a second time.

    Exit code 0 → success (row counts verified).
    Exit code 1 → verification failure (Postgres count < SQLite count, or a
    sampled primary key is missing), a row Postgres refused, or rows in the
    source with no tenant (nothing is copied).
    Exit code 2 → connection / import error, also when the connection is lost
    part-way, or tables in Postgres whose ids are not UUIDs (nothing is copied).
    """
    # --- validate source -------------------------------------------------
    require_local_path(source, "--source")
    require_local_path(report, "--report")
    if not source.exists():
        console.print(f"[red]Error:[/red] source database not found: {escape(source)}")
        raise typer.Exit(code=2)

    console.print(
        f"[bold]MetadataStore migration[/bold] "
        f"[cyan]{escape(source)}[/cyan] → [cyan]{escape(_redact_dsn(target))}[/cyan]"
    )

    try:
        refuse_database_in_sealed_capsule(source)
    except SealedCapsuleError as exc:
        console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(code=2) from exc

    # --- import psycopg --------------------------------------------------
    try:
        import psycopg  # noqa: PLC0415
    except ImportError:
        console.print(
            "[red]Error:[/red] psycopg is not installed. "
            f"Install the server extra: {rich_install_command('server')}"
        )
        raise typer.Exit(code=2) from None

    # --- open connections ------------------------------------------------
    try:
        sqlite_conn = sqlite3.connect(source)
        sqlite_conn.row_factory = sqlite3.Row
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]Error:[/red] cannot open SQLite source: {escape(exc)}")
        raise typer.Exit(code=2) from exc

    # --- the source must be a MetadataStore database ----------------------
    # Every absent table is skipped below, so a wrong or empty file used to
    # migrate nothing and still report PASS.
    try:
        names = {
            row[0]
            for row in sqlite_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    except sqlite3.DatabaseError as exc:
        console.print(f"[red]Error:[/red] cannot read SQLite source: {escape(exc)}")
        sqlite_conn.close()
        raise typer.Exit(code=2) from exc
    if not names.intersection(_TABLES):
        console.print(
            f"[red]Error:[/red] {escape(source)} holds no MetadataStore table "
            f"({', '.join(_TABLES)}). Nothing to migrate; the registry database "
            "is migrated with `nova migrate-to-postgres`.",
            highlight=False,
        )
        sqlite_conn.close()
        raise typer.Exit(code=2)

    no_tenant = _rows_without_tenant(sqlite_conn, names)
    if no_tenant:
        console.print(
            f"[red]Error:[/red] rows with no tenant_id, which Postgres cannot hold: "
            f"{', '.join(f'{table} {count}' for table, count in no_tenant.items())}. Nothing was "
            "copied or changed. Give each its tenant or delete it in a copy of the SQLite file "
            "(WHERE tenant_id IS NULL), and run this command on that copy.",
            highlight=False,
            soft_wrap=True,
        )
        sqlite_conn.close()
        raise typer.Exit(code=1)

    # Written last: naming the source here used to replace it with the report.
    require_writable_file(report, "--report", source=source)

    try:
        pg_conn = psycopg.connect(target, **connect_bounds(target))
    except Exception as exc:  # noqa: BLE001
        from novafabric.storage._postgres import connect_failure  # noqa: PLC0415

        # libpq quotes the part of the DSN it cannot parse, password included.
        console.print(
            f"[red]Error:[/red] {escape(connect_failure(psycopg, target, exc))}", soft_wrap=True
        )
        sqlite_conn.close()
        raise typer.Exit(code=2) from None

    # --- bootstrap Postgres schema ---------------------------------------
    try:
        unusable = _tables_with_non_uuid_ids(pg_conn)
        if not unusable:
            _ensure_pg_schema(pg_conn)
    except Exception as exc:  # noqa: BLE001
        console.print(
            f"[red]Error:[/red] schema bootstrap failed: {escape(postgres_problem(exc))}",
            soft_wrap=True,
        )
        sqlite_conn.close()
        pg_conn.close()
        raise typer.Exit(code=2) from exc

    if unusable:
        console.print(
            f"[red]Error:[/red] these tables in Postgres hold ids that are not of type uuid: "
            f"{', '.join(unusable)}. An earlier version of this command created such tables, and "
            "the server cannot use them. Nothing was copied or changed. Use an empty database as "
            "--target or, if the tables hold nothing you still need, drop them yourself and run "
            "this command again; the SQLite file is unchanged.",
            highlight=False,
            soft_wrap=True,
        )
        sqlite_conn.close()
        pg_conn.close()
        raise typer.Exit(code=2)

    # --- migrate tables --------------------------------------------------
    summary: dict[str, dict[str, int]] = {}
    verification_passed = True

    for table in _TABLES:
        try:
            result = _migrate_table(
                sqlite_conn=sqlite_conn,
                pg_conn=pg_conn,
                table=table,
                batch_size=batch_size,
            )
        except (sqlite3.Error, SourceTableError) as exc:
            reason = source_read_problem(exc) if isinstance(exc, sqlite3.Error) else str(exc)
            console.print(
                f"[red]FAIL[/red] {table}: the source cannot be read, and none of this table "
                f"was migrated: {escape(reason)}",
                soft_wrap=True,
            )
            sqlite_conn.close()
            pg_conn.close()
            raise typer.Exit(code=2) from None
        except psycopg.Error as exc:
            if _connection_lost(pg_conn, exc):
                raise _lost_connection_exit(sqlite_conn, pg_conn, table, exc) from exc
            # For example an id that is not a UUID, which the server cannot hold.
            console.print(
                f"[red]FAIL[/red] {table}: Postgres refused a row, and none of this "
                f"table was migrated: {escape(postgres_problem(exc))}",
                soft_wrap=True,
            )
            sqlite_conn.close()
            pg_conn.close()
            raise typer.Exit(code=1) from exc
        summary[table] = result

        if result["skipped"]:
            console.print(f"  [dim]{table}:[/dim] table not found in SQLite — skipped")
            continue

        sqlite_count = result["sqlite_rows"]
        pg_count = result["pg_rows"]
        written = result["written"]

        console.print(
            f"  [green]{table}:[/green] "
            f"SQLite={sqlite_count}  written={written}  Postgres={pg_count}"
        )

        # Verification: Postgres must have at least as many rows as SQLite
        if pg_count < sqlite_count:
            console.print(
                f"  [red]FAIL[/red] {table}: "
                f"Postgres ({pg_count}) < SQLite ({sqlite_count})"
            )
            verification_passed = False

        # 1 % checksum sample
        try:
            if sqlite_count > 0 and not _checksum_sample(sqlite_conn, pg_conn, table):
                verification_passed = False
        except psycopg.Error as exc:
            if not _connection_lost(pg_conn, exc):
                raise
            raise _lost_connection_exit(sqlite_conn, pg_conn, table, exc) from exc

    sqlite_conn.close()
    pg_conn.close()

    # --- report ----------------------------------------------------------
    _print_summary_table(summary)

    if report is not None:
        report_data = {
            "verification_passed": verification_passed,
            "tables": summary,
        }
        report.write_text(json.dumps(report_data, indent=2))
        console.print(f"\n[dim]Report written to:[/dim] {escape(report)}")

    if verification_passed:
        console.print("\n[bold green]PASS[/bold green] — row counts verified.")
    else:
        console.print(
            "\n[bold red]FAIL[/bold red] — verification failed. "
            "Check the output above."
        )
        raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# upgrade (nova db upgrade → alembic upgrade head)
# ---------------------------------------------------------------------------


def _alembic_ini_path(backend: str) -> Path | None:
    """Locate the packaged alembic.ini for *backend*, or None."""
    from importlib.resources import files  # noqa: PLC0415

    migrations_pkg = f"novafabric.metadata_store.migrations.{backend}"
    try:
        ini_path = Path(str(files(migrations_pkg).joinpath("alembic.ini")))
    except Exception:  # noqa: BLE001
        ini_path = Path(__file__).parent / "migrations" / backend / "alembic.ini"
    return ini_path if ini_path.exists() else None


def _alembic_argv(ini_path: str | Path, revision: str) -> list[str]:
    """Return the argv that runs alembic *in the interpreter running nova*.

    B13: this used to be a bare ``["alembic", ...]``. The console script is
    installed by the ``server`` extra, but a subprocess only finds it if the
    venv's ``bin/`` is on ``PATH`` — which is not true under ``uv run``, a
    systemd unit, or any wrapper that invokes the interpreter by absolute
    path. There the bare name raised ``FileNotFoundError: 'alembic'`` out of
    ``subprocess.run`` with no message of ours, and on a Postgres deployment
    that left the metadata schema uncreated (see the fail-open note in
    ``server/app.py``'s lifespan). ``sys.executable -m alembic`` resolves
    through the same interpreter that already imports novafabric, so it
    cannot miss an alembic that is installed.
    """
    import sys  # noqa: PLC0415

    return [sys.executable, "-m", "alembic", "-c", str(ini_path), "upgrade", revision]


#: Actionable text when alembic is not importable at all (as opposed to not on PATH).
_ALEMBIC_MISSING_HINT = (
    "alembic is not installed in this interpreter. Install the server extra: "
    "`pip install 'novafabric[server]'` (or `uv sync --all-extras` in a checkout)."
)

#: What every migration track imports (both env.py trees use alembic + SQLAlchemy).
#: Both ship in the ``server`` extra, never in the base install.
_MIGRATION_MODULES = ("alembic", "sqlalchemy")


def _missing_migration_modules() -> list[str]:
    """The migration modules this interpreter cannot import (no import is run)."""
    import importlib.util  # noqa: PLC0415

    missing: list[str] = []
    for name in _MIGRATION_MODULES:
        try:
            found = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            missing.append(name)
    return missing


def _migration_deps_message(missing: list[str]) -> str:
    """Plain-text refusal naming the missing modules and the one-line fix."""
    return (
        f"nova db upgrade needs {' and '.join(missing)}, which ship in the server "
        "extra and are not installed in this interpreter. Install them with "
        "`pip install 'novafabric[server]'` (or `uv sync --all-extras` in a checkout). "
        "Local mode does not need this command: the local SQLite stores create "
        "their own tables on first use."
    )


def run_alembic_upgrade(
    backend: str, *, dsn: str | None = None, revision: str = "head"
) -> tuple[bool, str]:
    """Programmatic ``alembic upgrade`` (ADR-0217 restore step shares this).

    Unlike the Typer command, output is captured and returned; the DSN is
    passed to the child via env only and scrubbed from any surfaced text.
    """
    import subprocess  # noqa: PLC0415

    backend = backend.lower()
    if backend not in ("sqlite", "postgres"):
        return False, f"unknown backend {backend!r} — choose 'sqlite' or 'postgres'"
    missing = _missing_migration_modules()
    if missing:
        return False, _migration_deps_message(missing)
    ini_path = _alembic_ini_path(backend)
    if ini_path is None:
        return False, f"alembic.ini not found for backend {backend!r}"

    env = os.environ.copy()
    if backend == "postgres":
        resolved = dsn or env.get("NOVAFABRIC_METADATA_DSN", "")
        if not resolved:
            return False, (
                "no Postgres DSN — pass one or set NOVAFABRIC_METADATA_DSN"
            )
        env["NOVAFABRIC_METADATA_DSN"] = resolved
        scrub = resolved
    else:
        env[_nf_paths.METADATA_DB_PATH_ENV] = str(_nf_paths.metadata_db_path())
        scrub = None

    try:
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            _alembic_argv(ini_path, revision),
            env=env,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        # B13: never surface a bare FileNotFoundError to the caller.
        return False, _ALEMBIC_MISSING_HINT
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "no output").strip()
        # SQLAlchemy ends with the statement, which can fill the whole tail kept below.
        detail = (detail.rpartition("\n[SQL: ")[0] or detail).strip()
        if scrub:
            detail = detail.replace(scrub, "<dsn redacted>")
        return False, f"alembic exited {proc.returncode}: {detail[-500:]}"
    return True, f"alembic upgrade {escape(revision)} complete (backend={backend})"


@metadata_db_app.command("upgrade")
def db_upgrade_cmd(
    backend: Annotated[
        str,
        typer.Option(
            "--backend",
            help="Target backend: 'sqlite' or 'postgres'.",
        ),
    ] = "sqlite",
    revision: Annotated[
        str,
        typer.Option(
            "--revision",
            help="Alembic revision target (default: 'head'). "
                 "Use a specific revision ID (e.g. 'v001') to stop before gated migrations.",
        ),
    ] = "head",
    track: Annotated[
        str,
        typer.Option(
            "--track",
            help="Migration track: 'metadata' (MetadataStore tier, default — "
            "unchanged behavior) or 'registry' (the registry/server DB the "
            "server lifespan opens and `nova backup create --profile pg` dumps; "
            "ADR-0211 D5).",
        ),
    ] = "metadata",
) -> None:
    """Run ``alembic upgrade <revision>`` for the selected migration track.

    Two parallel alembic tracks exist (ADR-0211): ``--track metadata``
    (default) migrates the MetadataStore tier — sqlite reads
    NOVAFABRIC_METADATA_DB_PATH (default $NOVAFABRIC_HOME/metadata.db; the
    registry's NOVAFABRIC_DB_PATH is not read), postgres reads
    NOVAFABRIC_METADATA_DSN. ``--track registry`` (experimental) migrates the
    registry/server database — sqlite uses the registry DB path
    ($NOVAFABRIC_HOME/registry.db), postgres reads NOVAFABRIC_POSTGRES_DSN. The
    server's schema-skew guard names the registry track.

    Requires the server extra (alembic + SQLAlchemy): pip install
    'novafabric\\[server]'. Without it the command exits 2 with that hint before
    touching any database. Local mode does not need it: the SQLite stores create
    their own tables on first use.
    """
    import subprocess  # noqa: PLC0415
    from importlib.resources import files  # noqa: PLC0415

    backend = backend.lower()
    if backend not in ("sqlite", "postgres"):
        console.print(
            f"[red]Error:[/red] unknown backend '{escape(backend)}'. "
            "Choose 'sqlite' or 'postgres'."
        )
        raise typer.Exit(code=2)

    track = track.lower()
    if track not in ("metadata", "registry"):
        console.print(
            f"[red]Error:[/red] unknown track '{escape(track)}'. "
            "Choose 'metadata' or 'registry'."
        )
        raise typer.Exit(code=2)

    # Both tracks run alembic + SQLAlchemy (server extra). Without them the
    # metadata track used to fail inside the child as a bare "alembic exited
    # with code 1" and the registry track as "(ModuleNotFoundError)".
    missing = _missing_migration_modules()
    if missing:

        # escape(): Rich would otherwise swallow "[server]" as a markup tag.
        console.print(
            f"[red]Error:[/red] {escape(_migration_deps_message(missing))}",
            highlight=False,
        )
        raise typer.Exit(code=2)

    if track == "registry":
        _upgrade_registry_track(backend, revision)
        return

    # Locate the alembic.ini for the chosen backend
    migrations_pkg = (
        f"novafabric.metadata_store.migrations.{backend}"
    )
    try:
        alembic_ini = files(migrations_pkg).joinpath("alembic.ini")
        ini_path = str(alembic_ini)
    except Exception:  # noqa: BLE001
        # Fallback: resolve from __file__
        here = Path(__file__).parent
        ini_path = str(here / "migrations" / backend / "alembic.ini")

    if not Path(ini_path).exists():
        console.print(
            f"[red]Error:[/red] alembic.ini not found at {escape(ini_path)}"
        )
        raise typer.Exit(code=2)

    console.print(
        f"[bold]Running alembic upgrade {escape(revision)}[/bold] "
        f"(backend=[cyan]{backend}[/cyan])"
    )
    console.print(f"  config: [dim]{escape(ini_path)}[/dim]")

    # Build env for the subprocess
    env = os.environ.copy()
    if backend == "postgres":
        dsn = env.get("NOVAFABRIC_METADATA_DSN", "")
        if not dsn:
            console.print(
                "[red]Error:[/red] NOVAFABRIC_METADATA_DSN is not set. "
                "Export it before running upgrade against postgres."
            )
            raise typer.Exit(code=2)
        _require_answering_postgres(dsn, "NOVAFABRIC_METADATA_DSN")
    else:
        db_path = str(_nf_paths.metadata_db_path())
        env[_nf_paths.METADATA_DB_PATH_ENV] = db_path
        console.print(f"  db_path: [dim]{escape(db_path)}[/dim]")
        note = _legacy_db_path_note()
        if note:
            console.print(f"  [yellow]note:[/yellow] {note}", highlight=False)
        _prepare_sqlite_target(Path(db_path))

    try:
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            _alembic_argv(ini_path, revision),
            env=env,
            capture_output=False,
        )
    except FileNotFoundError as exc:
        # B13: never surface a bare FileNotFoundError to the operator.
        console.print(f"[red]Error:[/red] {escape(_ALEMBIC_MISSING_HINT)}", highlight=False)
        raise typer.Exit(code=2) from exc

    if proc.returncode != 0:
        console.print(
            f"[red]Error:[/red] alembic exited with code {proc.returncode}"
        )
        raise typer.Exit(code=proc.returncode)

    console.print(f"[bold green]upgrade {escape(revision)} complete.[/bold green]")


def _require_answering_postgres(dsn: str, variable: str) -> None:
    """Exit with one message unless *dsn*, from *variable*, names a Postgres that answers.

    Alembic reports either problem as a traceback, or as a bare exception name, and
    waits 130 seconds for a host that drops packets.
    """
    scheme, _, rest = dsn.partition("://")
    dialect, _, driver = scheme.partition("+")
    if not rest or dialect not in ("postgresql", "postgres"):
        # Not shown: it may hold a password.
        console.print(f"[red]Error:[/red] {variable} is not a postgresql:// URL.")
        raise typer.Exit(code=2)
    if driver not in ("", "psycopg"):
        return  # another driver, chosen by name: its options need not be libpq's

    import psycopg  # noqa: PLC0415

    from novafabric.storage._postgres import connect_failure  # noqa: PLC0415

    plain = f"{dialect}://{rest}"
    try:
        psycopg.connect(plain, **connect_bounds(plain)).close()
    except Exception as exc:  # noqa: BLE001 — any failure is reported, scrubbed
        console.print(
            f"[red]Error:[/red] {variable}: {escape(connect_failure(psycopg, plain, exc))}",
            highlight=False,
            soft_wrap=True,
        )
        raise typer.Exit(code=1) from None


def _legacy_db_path_note() -> str | None:
    """Tell an operator who set NOVAFABRIC_DB_PATH that it no longer selects this DB (L20)."""
    if not os.environ.get("NOVAFABRIC_DB_PATH", "").strip():
        return None
    if os.environ.get(_nf_paths.METADATA_DB_PATH_ENV, "").strip():
        return None
    return (
        "NOVAFABRIC_DB_PATH is set, but it names the registry DB and is not read by "
        "the metadata track; set NOVAFABRIC_METADATA_DB_PATH to choose the metadata "
        "DB (use --track registry to migrate the registry DB)."
    )


def _prepare_sqlite_target(db_path: Path) -> None:
    """Create the folder of *db_path* and check that alembic can write there.

    Alembic does not create the folder, and it reports a target it cannot open as a
    traceback or a bare exception name. Exit 2 with one line instead.
    """
    try:
        refuse_database_in_sealed_capsule(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(connect_sqlite(db_path)) as conn, naming_database(db_path):
            conn.execute("BEGIN IMMEDIATE")
            conn.rollback()
    except DatabaseUnusableError as exc:
        problem = str(exc)
    except OSError as exc:
        problem = f"cannot create {db_path.parent}: {exc.strerror or exc}"
    except sqlite3.Error:
        return  # busy, or not a database: alembic says so
    else:
        return
    console.print(f"[red]Error:[/red] {escape(problem)}", highlight=False, soft_wrap=True)
    raise typer.Exit(code=2)


def _upgrade_registry_track(backend: str, revision: str) -> None:
    """``nova db upgrade --track registry`` (ADR-0211 D5, experimental).

    Programmatic alembic against the registry-track trees (packaged in wheels,
    source checkout in dev) — works from a non-checkout install. The DSN is
    never printed.
    """
    from novafabric.migrations.registry_track import (  # noqa: PLC0415
        RegistryMigrationsUnavailableError,
        registry_alembic_config,
    )

    if backend == "postgres":
        dsn = os.environ.get("NOVAFABRIC_POSTGRES_DSN", "")
        if not dsn:
            console.print(
                "[red]Error:[/red] NOVAFABRIC_POSTGRES_DSN is not set. "
                "Export it before running --track registry against postgres."
            )
            raise typer.Exit(code=2)
        _require_answering_postgres(dsn, "NOVAFABRIC_POSTGRES_DSN")
        url = dsn
        target_desc = "postgres (NOVAFABRIC_POSTGRES_DSN)"
    else:
        from novafabric.registry.store import get_db_path  # noqa: PLC0415

        db_path = get_db_path()
        _prepare_sqlite_target(db_path)
        url = f"sqlite:///{db_path}"
        target_desc = str(db_path)

    console.print(
        f"[bold]Running alembic upgrade {escape(revision)}[/bold] "
        f"(track=[cyan]registry[/cyan], backend=[cyan]{backend}[/cyan])"
    )
    console.print(f"  target: [dim]{escape(target_desc)}[/dim]")

    try:
        from alembic import command  # noqa: PLC0415

        cfg = registry_alembic_config(backend, url=url)
        command.upgrade(cfg, revision)
    except RegistryMigrationsUnavailableError as exc:
        console.print(f"[red]Error:[/red] {escape(exc)}")
        raise typer.Exit(code=2) from exc
    except Exception as exc:  # noqa: BLE001 — alembic/db failure; no DSN echo
        console.print(
            f"[red]Error:[/red] alembic upgrade failed ({type(exc).__name__})"
        )
        raise typer.Exit(code=1) from exc

    console.print(
        f"[bold green]upgrade {escape(revision)} complete (registry track).[/bold green]"
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


# The column types and keys of ``PostgresMetadataStore.bootstrap`` and migration v001:
# with TEXT ids neither could add the tenant policy, so the server could not use the
# migrated database and ``nova db upgrade`` failed on it.
_PG_DDL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id            UUID,
    tenant_id         UUID,
    event_type        TEXT,
    global_run_id     UUID,
    started_at        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status            TEXT DEFAULT 'pending',
    world_size        BIGINT,
    expected_children BIGINT,
    children_arrived  BIGINT DEFAULT 0,
    PRIMARY KEY (run_id, tenant_id, started_at)
);
CREATE TABLE IF NOT EXISTS capsules (
    capsule_uri TEXT PRIMARY KEY,
    run_id      UUID,
    tenant_id   UUID
);
CREATE TABLE IF NOT EXISTS signatures (
    run_id         UUID,
    tenant_id      UUID,
    signature_hash TEXT,
    payload_json   JSONB,
    PRIMARY KEY (run_id, tenant_id, signature_hash)
);
CREATE TABLE IF NOT EXISTS retention_policies (
    tenant_id   UUID PRIMARY KEY,
    policy_json JSONB
);
"""



def _pg_conflict_target(pg_conn: Any, table: str) -> str:
    """Return the ``ON CONFLICT`` target for *table*, read from the live schema.

    Returns the primary-key columns as ``"(col, ...)"``, or ``""`` when the table
    has no primary key (in which case the caller omits the ON CONFLICT clause and
    the insert is not idempotent — the pre-existing behaviour for unknown tables).
    """
    row = pg_conn.execute(
        """
        SELECT string_agg(a.attname, ', ' ORDER BY k.ord)
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum
        WHERE con.contype = 'p' AND c.relname = %s AND c.relnamespace = 'public'::regnamespace
        """,
        (table,),
    ).fetchone()
    cols = row[0] if row and row[0] else ""
    return f"({cols})" if cols else ""


def _rows_without_tenant(sqlite_conn: sqlite3.Connection, names: set[str]) -> dict[str, int]:
    """Count the rows with no tenant, per table whose Postgres key needs one."""
    counts: dict[str, int] = {}
    for table in ("runs", "signatures", "retention_policies"):
        if table not in names:
            continue
        try:
            row = sqlite_conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE tenant_id IS NULL"  # noqa: S608
            ).fetchone()
        except sqlite3.Error:
            continue  # no such column, or a damaged file: the copy reports it
        if row[0]:
            counts[table] = int(row[0])
    return counts


def _tables_with_non_uuid_ids(pg_conn: Any) -> list[str]:
    """Name the existing target tables whose ``run_id`` or ``tenant_id`` is not a uuid.

    ``CREATE TABLE IF NOT EXISTS`` keeps such a table, the copy then reports PASS, and
    the server fails on its first use of it.
    """
    # In its own transaction: one left open would turn the commit of
    # ``_ensure_pg_schema`` into a savepoint.
    with pg_conn.transaction():
        rows = pg_conn.execute(
            """
            SELECT t.name FROM unnest(%s::text[]) WITH ORDINALITY AS t(name, ord)
            WHERE EXISTS (
                SELECT 1 FROM pg_attribute
                WHERE attrelid = to_regclass(t.name) AND attname IN ('run_id', 'tenant_id')
                  AND NOT attisdropped AND atttypid <> 'uuid'::regtype
            )
            ORDER BY t.ord
            """,
            (list(_TABLES),),
        )
        return [row[0] for row in rows]


def _connection_lost(pg_conn: Any, exc: Any) -> bool:
    """Whether *exc* means that the connection is gone, not that a row was refused."""
    # Class 08 is a connection exception; 57P is a server that shut down or ended the session.
    return bool(pg_conn.closed) or (exc.sqlstate or "").startswith(("08", "57P"))


def _lost_connection_exit(
    sqlite_conn: sqlite3.Connection, pg_conn: Any, table: str, exc: Exception
) -> typer.Exit:
    """Report a connection lost at *table*, close both ends, and return the exit to raise."""
    console.print(
        f"[red]Error:[/red] lost the connection to Postgres while migrating {table}: "
        f"{escape(postgres_problem(exc))}. The migration is not complete. Run the command again: "
        "rows already in Postgres are skipped.",
        highlight=False,
        soft_wrap=True,
    )
    sqlite_conn.close()
    pg_conn.close()
    return typer.Exit(code=2)


def _ensure_pg_schema(pg_conn: Any) -> None:
    """Create tables in Postgres if they don't already exist (no RLS)."""
    # Execute each CREATE TABLE separately — psycopg can't run semicolon-separated batches
    statements = [s.strip() for s in _PG_DDL.split(";") if s.strip()]
    with pg_conn.transaction():
        for stmt in statements:
            pg_conn.execute(stmt)
        # Under the key an earlier release made, a second tenant's signature is skipped.
        pg_conn.execute(PG_KEY_BY_TENANT)


class SourceTableError(Exception):
    """A source table does not have the columns this migration needs."""


#: Where ``_migrate_table`` collects the runs before it adds them to ``runs``.
_STAGED_RUNS = "nova_staged_runs"


def _add_staged_runs(pg_conn: Any, columns: list[str]) -> int:
    """Add each staged run that ``runs`` does not hold yet; return how many were added.

    The key of ``runs`` also holds ``started_at``, so ``ON CONFLICT`` would let a run that
    is there under another start time in a second time. A server can register runs
    meanwhile: the lock keeps it out until the caller commits, and is released then.
    """
    # The column is NOT NULL here, while the SQLite store keeps a run registered without a
    # start time as NULL: register_run's rule applies, the time of writing.
    values = ", ".join(
        "COALESCE(started_at, CURRENT_TIMESTAMP)" if col == "started_at" else col
        for col in columns
    )
    # One id written in two ways is two rows in SQLite and one run here.
    order = "run_id, tenant_id" + (", started_at" if "started_at" in columns else "")
    pg_conn.execute("LOCK TABLE runs IN SHARE ROW EXCLUSIVE MODE")
    added: int = pg_conn.execute(
        f"INSERT INTO runs ({', '.join(columns)}) "  # noqa: S608
        f"SELECT DISTINCT ON (run_id, tenant_id) {values} FROM {_STAGED_RUNS} AS staged "
        "WHERE NOT EXISTS (SELECT 1 FROM runs WHERE runs.run_id = staged.run_id "
        f"AND runs.tenant_id = staged.tenant_id) ORDER BY {order}"
    ).rowcount
    return added


def _migrate_table(
    *,
    sqlite_conn: sqlite3.Connection,
    pg_conn: Any,
    table: str,
    batch_size: int,
) -> dict[str, int]:
    """Migrate a single table from SQLite to Postgres.

    Returns a dict with keys:
      skipped      (1 if table absent in SQLite, else 0)
      sqlite_rows  (row count in SQLite)
      written      (rows inserted into Postgres this run)
      pg_rows      (row count in Postgres after migration)
    """
    # Check if table exists in SQLite
    exists = sqlite_conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if exists is None:
        return {"skipped": 1, "sqlite_rows": 0, "written": 0, "pg_rows": 0}

    # Fetch all rows from SQLite
    cursor = sqlite_conn.execute(f"SELECT * FROM {table}")  # noqa: S608
    columns = [desc[0] for desc in cursor.description]
    rows = cursor.fetchall()
    sqlite_count = len(rows)

    if sqlite_count == 0:
        pg_count = pg_conn.execute(              f"SELECT COUNT(*) FROM {table}"  # noqa: S608
        ).fetchone()[0]
        return {"skipped": 0, "sqlite_rows": 0, "written": 0, "pg_rows": pg_count}

    # Build ON CONFLICT DO NOTHING INSERT
    placeholders = ", ".join(["%s"] * len(columns))
    col_names = ", ".join(columns)

    # Determine conflict target from the LIVE schema, not a hardcoded map.
    #
    # Postgres infers the arbiter index from these columns and requires an exact
    # match, failing with `InvalidColumnReference` at INSERT time rather than at
    # parse time — so a stale target surfaces as a migration that dies partway
    # through. It cannot be hardcoded because the target database legitimately
    # has two different shapes: `_PG_DDL` below bootstraps an unpartitioned
    # `runs` with PRIMARY KEY (run_id, tenant_id), while a server-mode database
    # migrated by alembic has it range-partitioned on `started_at` (ADR-0051,
    # widened by RFC-0001), which forces the partition column into the key.
    # A map matching one shape is guaranteed wrong against the other; asking the
    # database is correct against both. (`runs` itself is added by _add_staged_runs.)
    conflict_target = _pg_conflict_target(pg_conn, table)
    if conflict_target:
        on_conflict = f"ON CONFLICT {conflict_target} DO NOTHING"
    else:
        on_conflict = ""

    sql = (
        f"INSERT INTO {table} ({col_names}) VALUES ({placeholders}) {on_conflict}"  # noqa: S608
    )
    if table == "runs":
        if absent := [col for col in ("run_id", "tenant_id") if col not in columns]:
            raise SourceTableError(f"no such column: {', '.join(absent)}")
        # Staged first, so that the lock _add_staged_runs takes is held only briefly.
        pg_conn.execute(
            f"CREATE TEMP TABLE {_STAGED_RUNS} ON COMMIT DROP AS "  # noqa: S608
            f"SELECT {col_names} FROM runs WITH NO DATA"
        )
        sql = f"INSERT INTO {_STAGED_RUNS} ({col_names}) VALUES ({placeholders})"  # noqa: S608

    total_written = 0
    # Batch insert
    for i in range(0, sqlite_count, batch_size):
        batch = [
            tuple(
                utc_if_naive(value) if col == "started_at" else value
                for col, value in zip(columns, row, strict=True)
            )
            for row in rows[i : i + batch_size]
        ]
        with pg_conn.transaction():
            for row_vals in batch:
                # 0 when the row was already there and was skipped.
                total_written += pg_conn.execute(sql, row_vals).rowcount
    if table == "runs":
        total_written = _add_staged_runs(pg_conn, columns)

    # Commit explicitly. psycopg3 starts an implicit transaction on the first bare
    # execute() — the `SELECT * FROM {table}` read above does exactly that — after
    # which every `with pg_conn.transaction()` block is a *nested* block and issues
    # a SAVEPOINT, not a COMMIT. Releasing a savepoint does not commit the enclosing
    # transaction, so without this the whole migration was discarded when the
    # connection closed: the rows were visible to this connection (and therefore to
    # the verification count below, which reported "PASS"), and gone to everyone
    # else. Only `_ensure_pg_schema` survived, because its transaction() block is
    # the outermost one and does commit — which is why the tables existed but were
    # empty.
    pg_conn.commit()

    pg_count = pg_conn.execute(          f"SELECT COUNT(*) FROM {table}"  # noqa: S608
    ).fetchone()[0]

    return {
        "skipped": 0,
        "sqlite_rows": sqlite_count,
        "written": total_written,
        "pg_rows": pg_count,
    }


def _checksum_sample(
    sqlite_conn: sqlite3.Connection,
    pg_conn: Any,
    table: str,
) -> bool:
    """Pick 1% of rows (min 1) from SQLite and verify they exist in Postgres by PK.

    Returns False when a sampled row is missing."""
    pks: dict[str, tuple[str, ...]] = {
        "runs": ("run_id", "tenant_id"),
        "capsules": ("capsule_uri",),
        "signatures": ("run_id", "tenant_id", "signature_hash"),
        "retention_policies": ("tenant_id",),
    }
    pk_cols = pks.get(table)
    if not pk_cols:
        return True

    all_rows = sqlite_conn.execute(
        f"SELECT {', '.join(pk_cols)} FROM {table}"  # noqa: S608
    ).fetchall()
    if not all_rows:
        return True

    sample_size = max(1, len(all_rows) // 100)
    sample = random.sample(all_rows, min(sample_size, len(all_rows)))

    where_clause = " AND ".join([f"{col} = %s" for col in pk_cols])
    found = True
    for row in sample:
        result = pg_conn.execute(              f"SELECT 1 FROM {table} WHERE {where_clause}",  # noqa: S608
            tuple(str(v) for v in row),
        ).fetchone()
        if result is None:
            found = False
            console.print(
                f"  [red]FAIL[/red] checksum sample miss in {table}: "
                f"PK={escape(repr(tuple(row)))} not found in Postgres"
            )
    return found


def _print_summary_table(summary: dict[str, dict[str, int]]) -> None:
    """Print a Rich table summarising migration results per table."""
    tbl = Table(show_header=True, header_style="bold")
    tbl.add_column("Table")
    tbl.add_column("SQLite rows", justify="right")
    tbl.add_column("Written", justify="right")
    tbl.add_column("Postgres total", justify="right")
    tbl.add_column("Status")

    for table, result in summary.items():
        if result["skipped"]:
            tbl.add_row(table, "—", "—", "—", "[dim]skipped[/dim]")
        else:
            ok = result["pg_rows"] >= result["sqlite_rows"]
            status = "[green]ok[/green]" if ok else "[red]mismatch[/red]"
            tbl.add_row(
                table,
                str(result["sqlite_rows"]),
                str(result["written"]),
                str(result["pg_rows"]),
                status,
            )

    console.print()
    console.print(tbl)


def _redact_dsn(dsn: str) -> str:
    """``host/dbname`` for display — never a user or password (review storage-backup-10)."""
    return redact_dsn(dsn)
