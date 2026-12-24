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
