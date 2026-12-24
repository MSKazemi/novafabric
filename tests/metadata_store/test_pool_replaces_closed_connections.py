"""A pooled connection that Postgres closed while idle does not fail the next request."""

from __future__ import annotations

import uuid
from contextlib import ExitStack

import psycopg
import pytest

pytest.importorskip("psycopg_pool")

from novafabric.metadata_store.postgres import PostgresMetadataStore  # noqa: E402

_POOL = 3


def _backend(store: PostgresMetadataStore) -> int:
    row = store._conn().execute("SELECT pg_backend_pid() AS pid").fetchone()
    assert row is not None
    return int(row["pid"])


def _close_idle(store: PostgresMetadataStore, dsn: str) -> None:
    """End every idle connection of the pool from the server side, as a restart does."""
    with ExitStack() as held:
        pids = [
            held.enter_context(store._pool.connection()).info.backend_pid for _ in range(_POOL)
        ]
    with psycopg.connect(dsn, autocommit=True) as admin:
        for pid in pids:
            admin.execute("SELECT pg_terminate_backend(%s, 5000)", (pid,))


def test_pg_requests_after_a_disconnect_succeed(postgres_url: str) -> None:
    PostgresMetadataStore(postgres_url).bootstrap()
    store = PostgresMetadataStore.with_pool(postgres_url, min_size=_POOL, max_size=_POOL)
    tenant, runs = uuid.uuid4(), [uuid.uuid4() for _ in range(_POOL)]
    try:
        store._pool.wait(timeout=30)
        _close_idle(store, postgres_url)
        for run in runs:
            with store.begin_tenant_context(tenant) as ctx:
                ctx.register_run(run, tenant)
        with store.begin_tenant_context(tenant) as ctx:
            assert all(ctx.lookup_run(run, tenant) for run in runs)
    finally:
        store.close()


def test_pg_a_write_cut_off_in_its_transaction_fails_and_is_not_retried(
    postgres_url: str,
) -> None:
    PostgresMetadataStore(postgres_url).bootstrap()
    store = PostgresMetadataStore.with_pool(postgres_url, min_size=1, max_size=1)
    tenant, run, bodies = uuid.uuid4(), uuid.uuid4(), 0
    try:
        with pytest.raises(psycopg.OperationalError):
            with store.begin_tenant_context(tenant) as ctx:
                bodies += 1
                ctx.register_run(run, tenant)
                with psycopg.connect(postgres_url, autocommit=True) as admin:
                    admin.execute("SELECT pg_terminate_backend(%s, 5000)", (_backend(store),))
                ctx.lookup_run(run, tenant)
        with store.begin_tenant_context(tenant) as ctx:
            assert ctx.lookup_run(run, tenant) is None
    finally:
        store.close()
    assert bodies == 1
