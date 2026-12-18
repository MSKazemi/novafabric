"""`nova restore --force` over a database that is already migrated (both tracks).

A pg-dump backup restored over the database it came from, or over any database
at head, is the rollback path an operator takes. `pg_restore --clean` cannot drop
the inherited constraints of the partitioned ``runs`` table, so a restore that
cleans in place fails on such a target. Runs against the shared testcontainers
Postgres in a database of its own. Skips only without Docker (the fixture); the
client tools (pg_dump, pg_restore, psql 16+) are required, so their absence fails
rather than skips.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")
pg_sql = pytest.importorskip("psycopg.sql")

from novafabric.backup.create import create_backup  # noqa: E402
from novafabric.backup.restore import RestoreError, restore_backup  # noqa: E402
from novafabric.metadata_store.cli import run_alembic_upgrade  # noqa: E402
from novafabric.metadata_store.postgres import PostgresMetadataStore  # noqa: E402
from novafabric.migrations.registry_track import upgrade_registry_to_head  # noqa: E402
from novafabric.registry.store import get_connection, init_schema  # noqa: E402


def _require_pg_client_tools() -> None:
    for tool in ("pg_dump", "pg_restore", "psql"):
        if shutil.which(tool) is None:
            pytest.fail(f"{tool} not on PATH: these tests need the PostgreSQL client tools")
    proc = subprocess.run(["pg_dump", "--version"], capture_output=True, text=True)
    major = int(proc.stdout.split()[-1].split(".")[0])
    if major < 16:
        pytest.fail(f"pg_dump {major} is older than the PostgreSQL 16 server")


def _new_database(postgres_url: str) -> str:
    dbname = f"restore_force_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{dbname}"')
    head, _, _ = postgres_url.rpartition("/")
    return f"{head}/{dbname}"


def _migrated_and_seeded(dsn: str, runs: int) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """Both tracks at head, as `nova db upgrade` and `--track registry` leave it."""
    ok, detail = run_alembic_upgrade("postgres", dsn=dsn)
    assert ok, detail
    upgrade_registry_to_head("postgres", dsn)
    store = PostgresMetadataStore(dsn)
    store.bootstrap()
    tenant = uuid.uuid4()
    run_ids = [uuid.uuid4() for _ in range(runs)]
    with store.begin_tenant_context(tenant) as scoped:
        for run_id in run_ids:
            scoped.register_run(run_id, tenant)
    return tenant, run_ids


def _runs_visible_to_the_app_role(dsn: str, tenant: uuid.UUID) -> int:
    """Rows of ``runs`` the application role sees for *tenant*, under RLS.

    The app role reaches its tables through the ``public`` schema, so this also
    fails if a restore left the schema without the app role's USAGE.
    """
    with psycopg.connect(dsn) as conn, conn.transaction():
        conn.execute("SET LOCAL ROLE novafabric_app")
        conn.execute("SELECT set_config('app.current_tenant_id', %s, true)", (str(tenant),))
        row = conn.execute("SELECT count(*) FROM runs").fetchone()
    assert row is not None
    return int(row[0])


def _home(path: Path) -> Path:
    path.mkdir()
    conn = get_connection(path / "registry.db")
    init_schema(conn)
    conn.close()
    return path


def test_force_restore_over_the_migrated_source_database_succeeds(
    postgres_url: str, tmp_path: Path, monkeypatch
) -> None:
    _require_pg_client_tools()
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    dsn = _new_database(postgres_url)
    tenant, run_ids = _migrated_and_seeded(dsn, runs=3)
    result = create_backup(
        tmp_path / "set.tar.gz", home=_home(tmp_path / "home"), profile="pg", dsn=dsn
    )

    # A run registered after the backup must be gone once the backup is restored.
    later = uuid.uuid4()
    with PostgresMetadataStore(dsn).begin_tenant_context(tenant) as scoped:
        scoped.register_run(later, tenant)

    out = restore_backup(result.archive_path, home=tmp_path / "home2", dsn=dsn, force=True)

    by_name = {s.name: s for s in out.steps}
    assert by_name["pg-restore"].ok, by_name["pg-restore"].detail
    assert out.ok is True, [(s.name, s.detail) for s in out.steps if not s.ok]
    assert "match the manifest" in by_name["verify-db-counts"].detail
    restored = PostgresMetadataStore(dsn)
    with restored.begin_tenant_context(tenant) as scoped:
        for run_id in run_ids:
            assert scoped.lookup_run(run_id, tenant) is not None
        assert scoped.lookup_run(later, tenant) is None
    # The app role still reads its tenant's rows, and RLS still hides the rest.
    assert _runs_visible_to_the_app_role(dsn, tenant) == len(run_ids)
    assert _runs_visible_to_the_app_role(dsn, uuid.uuid4()) == 0
    assert "pre-restore state dumped" in by_name["safety-dump"].detail


def test_a_failed_pg_restore_is_reported_and_leaves_the_target_unchanged(
    postgres_url: str, tmp_path: Path, monkeypatch
) -> None:
    _require_pg_client_tools()
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    dsn = _new_database(postgres_url)
    tenant, run_ids = _migrated_and_seeded(dsn, runs=2)
    result = create_backup(
        tmp_path / "set.tar.gz", home=_home(tmp_path / "home"), profile="pg", dsn=dsn
    )
    # pg_restore that always fails: the error must be surfaced, not swallowed.
    fake = tmp_path / "bin" / "pg_restore"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\necho 'pg_restore: error: simulated failure' >&2\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")

    target_home = tmp_path / "home2"
    with pytest.raises(RestoreError, match="simulated failure") as caught:
        restore_backup(result.archive_path, home=target_home, dsn=dsn, force=True)

    # The dump is read in pre-flight, so the failure stops the restore before
    # the home, the safety dump or the database is touched.
    assert dsn not in str(caught.value)
    assert not target_home.exists()
    with PostgresMetadataStore(dsn).begin_tenant_context(tenant) as scoped:
        for run_id in run_ids:
            assert scoped.lookup_run(run_id, tenant) is not None


def test_a_schema_holding_an_extension_is_refused_and_left_unchanged(
    postgres_url: str, tmp_path: Path, monkeypatch
) -> None:
    """The restore drops the dump's schemas; one holding an extension is refused first."""
    _require_pg_client_tools()
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    dsn = _new_database(postgres_url)
    tenant, run_ids = _migrated_and_seeded(dsn, runs=2)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS citext SCHEMA public")
    result = create_backup(
        tmp_path / "set.tar.gz", home=_home(tmp_path / "home"), profile="pg", dsn=dsn
    )

    target_home = tmp_path / "home2"
    with pytest.raises(RestoreError, match=r"citext \(schema public\)"):
        restore_backup(result.archive_path, home=target_home, dsn=dsn, force=True)

    assert not target_home.exists()  # refused in pre-flight: nothing was touched
    with psycopg.connect(dsn) as conn:
        assert (
            conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'citext'").fetchone()
            is not None
        )
    assert _runs_visible_to_the_app_role(dsn, tenant) == len(run_ids)


def test_a_psql_failure_mid_restore_rolls_everything_back(
    postgres_url: str, tmp_path: Path, monkeypatch
) -> None:
    """psql fails after the schemas were dropped and the dump replayed: all rolls back."""
    _require_pg_client_tools()
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    dsn = _new_database(postgres_url)
    tenant, run_ids = _migrated_and_seeded(dsn, runs=2)
    result = create_backup(
        tmp_path / "set.tar.gz", home=_home(tmp_path / "home"), profile="pg", dsn=dsn
    )
    later = uuid.uuid4()
    with PostgresMetadataStore(dsn).begin_tenant_context(tenant) as scoped:
        scoped.register_run(later, tenant)
    # The real psql, with one failing statement after the whole script, in the
    # same --single-transaction.
    real = shutil.which("psql")
    wrapper = tmp_path / "bin" / "psql"
    wrapper.parent.mkdir()
    wrapper.write_text(f'#!/bin/sh\nexec {real} "$@" --command "SELECT 1/0;"\n')
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{wrapper.parent}:{os.environ['PATH']}")

    out = restore_backup(result.archive_path, home=tmp_path / "home2", dsn=dsn, force=True)

    step = {s.name: s for s in out.steps}["pg-restore"]
    assert out.ok is False and step.ok is False
    assert "division by zero" in step.detail and "rolled back" in step.detail
    assert dsn not in step.detail
    assert out.moved_aside is not None
    assert (Path(out.moved_aside) / "db.pre-restore.pgdump").stat().st_size > 0
    with PostgresMetadataStore(dsn).begin_tenant_context(tenant) as scoped:
        for run_id in [*run_ids, later]:
            assert scoped.lookup_run(run_id, tenant) is not None
    assert _runs_visible_to_the_app_role(dsn, tenant) == len(run_ids) + 1


def test_a_hostile_schema_comment_on_the_target_is_data_not_a_psql_command(
    postgres_url: str, tmp_path: Path, monkeypatch
) -> None:
    r"""The target's own ``public`` comment is replayed as data, even with
    ``standard_conforming_strings = off``.

    The comment is ``x\';`` plus a newline plus ``\! touch MARKER``: in a plain
    ``'...'`` literal under that setting it ends the string and psql runs the
    shell command. The restore must keep it as the schema comment and run nothing.
    """
    _require_pg_client_tools()
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    dsn = _new_database(postgres_url)
    tenant, run_ids = _migrated_and_seeded(dsn, runs=2)
    result = create_backup(
        tmp_path / "set.tar.gz", home=_home(tmp_path / "home"), profile="pg", dsn=dsn
    )
    marker = tmp_path / "pwned"
    hostile = f"x\\';\n\\! touch {marker}\n--"
    dbname = dsn.rpartition("/")[2]
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(pg_sql.SQL("COMMENT ON SCHEMA public IS {}").format(pg_sql.Literal(hostile)))
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        conn.execute(
            pg_sql.SQL("ALTER DATABASE {} SET standard_conforming_strings = off").format(
                pg_sql.Identifier(dbname)
            )
        )

    out = restore_backup(result.archive_path, home=tmp_path / "home2", dsn=dsn, force=True)

    assert out.ok is True, [s for s in out.steps if not s.ok]
    assert not marker.exists(), "psql ran the shell command hidden in the schema comment"
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            "SELECT obj_description('public'::regnamespace, 'pg_namespace')"
        ).fetchone()
    assert row is not None and row[0] == hostile
    assert _runs_visible_to_the_app_role(dsn, tenant) == len(run_ids)
