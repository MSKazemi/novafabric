"""A start time without an offset is UTC, whatever time zone the Postgres session has."""

from __future__ import annotations

import uuid
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from typer.testing import CliRunner

from novafabric.metadata_store._keyset import utc_if_naive
from novafabric.metadata_store.cli import metadata_db_app
from novafabric.metadata_store.postgres import PostgresMetadataStore
from novafabric.metadata_store.sqlite import SQLiteMetadataStore

_NAIVE = "2026-10-01T10:00:00"
_UTC = datetime(2026, 10, 1, 10, tzinfo=timezone.utc)


def _elsewhere(dsn: str) -> str:
    """The same server, for a session that is not in UTC, with the server's tables."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "DROP TABLE IF EXISTS runs, capsules, signatures, retention_policies CASCADE"
        )
    PostgresMetadataStore(dsn).bootstrap()
    return make_conninfo(dsn, options="-c timezone=America/New_York")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (_NAIVE, _UTC),
        (datetime(2026, 10, 1, 10), _UTC),
        ("2026-10-01T10:00:00+02:00", "2026-10-01T10:00:00+02:00"),
        (_UTC.astimezone(timezone(timedelta(hours=2))), _UTC),
        (None, None),
        ("not a time", "not a time"),
    ],
)
def test_only_a_time_without_an_offset_changes(value: object, expected: object) -> None:
    assert utc_if_naive(value) == expected


def test_pg_a_registered_run_keeps_its_utc_start_time(postgres_url: str, tmp_path: Path) -> None:
    store = PostgresMetadataStore(_elsewhere(postgres_url))
    run_id, tenant = uuid.uuid4(), uuid.uuid4()

    with store.begin_tenant_context(tenant) as ctx:
        ctx.register_run(run_id, tenant, started_at=_NAIVE)
        row = ctx.lookup_run(run_id, tenant)

    assert row is not None
    assert row["started_at"] == _UTC


def test_pg_a_migrated_run_keeps_its_utc_start_time(postgres_url: str, tmp_path: Path) -> None:
    dsn = _elsewhere(postgres_url)
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    source = tmp_path / "metadata.db"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        local = SQLiteMetadataStore(source)
    local.bootstrap()
    local.register_run(run_id, tenant, started_at=_NAIVE)

    result = CliRunner().invoke(
        metadata_db_app, ["migrate-to-postgres", "--source", str(source), "--target", dsn]
    )

    assert result.exit_code == 0, result.output
    with PostgresMetadataStore(dsn).begin_tenant_context(tenant) as ctx:
        row = ctx.lookup_run(run_id, tenant)
    assert row is not None
    assert row["started_at"] == _UTC
