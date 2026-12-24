"""``nova db migrate-to-postgres`` leaves a database the server and the migrations accept."""

from __future__ import annotations

import uuid
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from click.testing import Result
from typer.testing import CliRunner

from novafabric.metadata_store import cli
from novafabric.metadata_store.cli import metadata_db_app
from novafabric.metadata_store.postgres import PostgresMetadataStore
from novafabric.metadata_store.sqlite import SQLiteMetadataStore

_TABLES = "runs, capsules, signatures, retention_policies"


@pytest.fixture(autouse=True)
def _clean_tables(postgres_url: str) -> Iterator[None]:
    """The session's database is shared, and its tables may have another shape."""

    def drop() -> None:
        with psycopg.connect(postgres_url, autocommit=True) as conn:
            conn.execute(f"DROP TABLE IF EXISTS {_TABLES} CASCADE")

    drop()
    yield
    drop()


def _source(tmp_path: Path, run_id: UUID | str, tenant: UUID, **fields: Any) -> Path:
    path = tmp_path / "metadata.db"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        store = SQLiteMetadataStore(path)
    store.bootstrap()
    store.register_run(run_id, tenant, **fields)  # type: ignore[arg-type]
    store.record_signature(run_id, tenant, "sig", {"k": "v"})  # type: ignore[arg-type]
    return path


def _migrate(source: Path, dsn: str) -> Result:
    return CliRunner().invoke(
        metadata_db_app, ["migrate-to-postgres", "--source", str(source), "--target", dsn]
    )


def _runs(dsn: str, tenant: UUID) -> list[dict[str, Any]]:
    with PostgresMetadataStore(dsn).begin_tenant_context(tenant) as ctx:
        return ctx.query_runs(tenant)[0]


def test_pg_the_server_can_use_a_database_the_command_created(
    postgres_url: str, tmp_path: Path
) -> None:
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    source = _source(tmp_path, run_id, tenant, started_at="2026-10-01T10:00:00+00:00")

    result = _migrate(source, postgres_url)

    assert result.exit_code == 0, result.output
    PostgresMetadataStore(postgres_url).bootstrap()  # what the server does first
    assert [row["run_id"] for row in _runs(postgres_url, tenant)] == [run_id]


def test_pg_an_id_the_server_cannot_hold_is_a_named_failure(
    postgres_url: str, tmp_path: Path
) -> None:
    source = _source(tmp_path, "not-a-uuid", uuid.uuid4())

    result = _migrate(source, postgres_url)

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "FAIL runs" in result.output
    assert "PASS" not in result.output


def test_pg_a_run_without_a_start_time_is_migrated_once(
    postgres_url: str, tmp_path: Path
) -> None:
    PostgresMetadataStore(postgres_url).bootstrap()
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    source = _source(tmp_path, run_id, tenant)

    for _ in range(2):
        result = _migrate(source, postgres_url)
        assert result.exit_code == 0, result.output

    rows = _runs(postgres_url, tenant)
    assert [row["run_id"] for row in rows] == [run_id]
    assert rows[0]["started_at"] is not None


def test_pg_a_run_the_server_already_has_is_not_added_again(
    postgres_url: str, tmp_path: Path
) -> None:
    store = PostgresMetadataStore(postgres_url)
    store.bootstrap()
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    with store.begin_tenant_context(tenant) as ctx:
        ctx.register_run(run_id, tenant)
    source = _source(tmp_path, run_id, tenant, started_at="2026-10-01T10:00:00+00:00")

    result = _migrate(source, postgres_url)

    assert result.exit_code == 0, result.output
    assert len(_runs(postgres_url, tenant)) == 1


def _tables(dsn: str) -> set[str]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        return {row[0] for row in rows}


@pytest.mark.parametrize(
    ("ddl", "named"),
    [
        ("CREATE TABLE runs (run_id TEXT, tenant_id TEXT)", "runs"),
        ("CREATE TABLE capsules (capsule_uri TEXT, run_id TEXT, tenant_id UUID)", "capsules"),
        (
            "CREATE TABLE signatures (run_id TEXT, tenant_id TEXT);"
            "CREATE TABLE retention_policies (tenant_id TEXT)",
            "signatures, retention_policies",
        ),
    ],
)
def test_pg_tables_with_text_ids_stop_the_command_before_it_changes_anything(
    postgres_url: str, tmp_path: Path, ddl: str, named: str
) -> None:
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        for statement in ddl.split(";"):
            conn.execute(statement)
    before = _tables(postgres_url)

    result = _migrate(_source(tmp_path, uuid.uuid4(), uuid.uuid4()), postgres_url)

    assert result.exit_code == 2, result.output
    assert f"not of type uuid: {named}. " in result.output
    assert "drop them yourself" in result.output and "PASS" not in result.output
    assert _tables(postgres_url) == before
    with psycopg.connect(postgres_url) as conn:
        for table in named.split(", "):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)


def test_pg_a_connection_lost_part_way_exits_2_and_a_second_run_completes(
    postgres_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    source = _source(tmp_path, run_id, tenant, started_at="2026-10-01T10:00:00+00:00")
    target_of = cli._pg_conflict_target

    def ends_the_session(pg_conn: Any, table: str) -> str:
        found = target_of(pg_conn, table)
        if table == "signatures":
            with psycopg.connect(postgres_url, autocommit=True) as admin:
                admin.execute("SELECT pg_terminate_backend(%s, 5000)", (pg_conn.info.backend_pid,))
        return found

    monkeypatch.setattr(cli, "_pg_conflict_target", ends_the_session)
    result = _migrate(source, postgres_url)

    assert result.exit_code == 2, result.output
    assert "lost the connection to Postgres while migrating signatures" in result.output
    assert "refused a row" not in result.output

    monkeypatch.undo()
    again = _migrate(source, postgres_url)
    assert again.exit_code == 0, again.output
    assert [row["run_id"] for row in _runs(postgres_url, tenant)] == [run_id]
