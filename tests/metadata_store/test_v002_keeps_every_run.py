"""``v002`` copies every run, or stops and names the one it cannot copy."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql

from novafabric.metadata_store.cli import run_alembic_upgrade

_INSERT = "INSERT INTO runs (run_id, tenant_id, started_at) VALUES (%s, %s, %s)"
_ROWS = "SELECT run_id, tenant_id FROM runs ORDER BY tenant_id"


@pytest.fixture()
def at_v001(postgres_url: str) -> Iterator[str]:
    """A database of its own at v001."""
    name = f"v002_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    parts = psycopg.conninfo.conninfo_to_dict(postgres_url)
    url = "postgresql://{user}:{password}@{host}:{port}/".format(**parts) + name
    ok, detail = run_alembic_upgrade("postgres", dsn=url, revision="v001")
    assert ok, detail
    yield url
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.mark.parametrize("started_at", ["2026-02-01T00:00:00Z", None])
@pytest.mark.parametrize("revision", ["v002", "head"])
def test_pg_two_tenants_with_the_same_run_and_time_both_stay(
    at_v001: str, started_at: str | None, revision: str
) -> None:
    run, tenants = uuid.uuid4(), sorted([uuid.uuid4(), uuid.uuid4()])
    with psycopg.connect(at_v001) as conn:
        for tenant in tenants:
            conn.execute(_INSERT, (run, tenant, started_at))

    ok, detail = run_alembic_upgrade("postgres", dsn=at_v001, revision=revision)

    assert ok, detail
    with psycopg.connect(at_v001) as conn:
        assert conn.execute(_ROWS).fetchall() == [(run, tenant) for tenant in tenants]


@pytest.mark.parametrize("revision", ["v002", "head"])
def test_pg_runs_outside_the_declared_quarters_are_kept(at_v001: str, revision: str) -> None:
    tenant, runs = uuid.uuid4(), {uuid.uuid4(), uuid.uuid4()}
    with psycopg.connect(at_v001) as conn:
        for run, when in zip(runs, ("2023-12-31T23:00:00Z", "2028-01-01T00:00:00Z"), strict=True):
            conn.execute(_INSERT, (run, tenant, when))

    ok, detail = run_alembic_upgrade("postgres", dsn=at_v001, revision=revision)

    assert ok, detail
    with psycopg.connect(at_v001) as conn:
        assert {row[0] for row in conn.execute(_ROWS)} == runs


def test_pg_a_downgrade_names_the_run_it_cannot_keep_and_changes_nothing(at_v001: str) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine

    from novafabric.metadata_store.dsn import to_sqlalchemy_url
    from novafabric.metadata_store.migrations.postgres.versions import v002_partition_ddl

    ok, detail = run_alembic_upgrade("postgres", dsn=at_v001, revision="v002")
    assert ok, detail
    run, tenant = uuid.uuid4(), uuid.uuid4()
    with psycopg.connect(at_v001) as conn:
        for when in ("2026-02-01T00:00:00Z", "2026-02-02T00:00:00Z"):
            conn.execute(_INSERT, (run, tenant, when))

    engine = create_engine(to_sqlalchemy_url(at_v001))
    try:
        with pytest.raises(Exception, match=str(run)):
            with engine.begin() as connection:
                with Operations.context(MigrationContext.configure(connection)):
                    v002_partition_ddl.downgrade()
    finally:
        engine.dispose()

    with psycopg.connect(at_v001) as conn:
        assert conn.execute(_ROWS).fetchall() == [(run, tenant)] * 2
