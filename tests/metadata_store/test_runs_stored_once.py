"""A run registered twice at the same moment is stored once, and an old double reads as one run.

``runs`` is partitioned by ``started_at``, so no key can make ``(run_id, tenant_id)`` unique
(ADR-0226). The first writer's transaction stays open here until the second one has reached
the database, so every test meets the race on each run and not only sometimes.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import threading
import time
import uuid
import warnings
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from typer.testing import CliRunner

from novafabric.metadata_store.cli import metadata_db_app
from novafabric.metadata_store.postgres import PostgresMetadataStore
from novafabric.metadata_store.sqlite import SQLiteMetadataStore

pytestmark = pytest.mark.xdist_group("metadata-store-postgres")

_JANUARY = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
_JUNE = dt.datetime(2026, 6, 1, tzinfo=dt.UTC)


@pytest.fixture()
def store(postgres_url: str) -> PostgresMetadataStore:
    s = PostgresMetadataStore(dsn=postgres_url)
    s.bootstrap()
    return s


def _starts(dsn: str, run_id: UUID) -> list[dt.datetime]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT started_at FROM runs WHERE run_id = %s ORDER BY started_at", (run_id,)
        )
        return [row[0] for row in rows]


def _waits_for_a_lock(dsn: str) -> bool:
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND wait_event_type = 'Lock'"
        ).fetchone()
        return bool(row and row[0])


def _meanwhile(dsn: str, second: Callable[[], None]) -> Callable[[], list[Exception]]:
    """Start *second*; return once it ended or waits. The result ends it and gives its errors."""
    errors: list[Exception] = []

    def run() -> None:
        try:
            second()
        except Exception as exc:  # noqa: BLE001 - reported by the test
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 60
    while thread.is_alive() and not _waits_for_a_lock(dsn):
        assert time.monotonic() < deadline, "the second writer neither ended nor waited"
        time.sleep(0.05)

    def finish() -> list[Exception]:
        thread.join(60)
        assert not thread.is_alive()
        return errors

    return finish


@pytest.mark.parametrize(
    ("first", "second"),
    [(None, None), (_JANUARY, _JUNE), (_JUNE, _JANUARY), (_JANUARY, _JANUARY)],
    ids=["no-start", "later-start", "earlier-start", "same-start"],
)
def test_pg_two_registrations_at_once_store_one_run(
    store: PostgresMetadataStore,
    postgres_url: str,
    first: dt.datetime | None,
    second: dt.datetime | None,
) -> None:
    run_id, tenant = uuid.uuid4(), uuid.uuid4()

    def register_again() -> None:
        with PostgresMetadataStore(dsn=postgres_url).begin_tenant_context(tenant) as ctx:
            ctx.register_run(run_id, tenant, started_at=second)

    with store.begin_tenant_context(tenant) as ctx:
        ctx.register_run(run_id, tenant, started_at=first)
        finish = _meanwhile(postgres_url, register_again)

    assert finish() == []
    starts = _starts(postgres_url, run_id)
    assert len(starts) == 1
    assert first is None or starts == [first]


def test_pg_another_run_or_tenant_does_not_wait(
    store: PostgresMetadataStore, postgres_url: str
) -> None:
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    bounded = PostgresMetadataStore(dsn=postgres_url, statement_timeout_ms=5000)

    with store.begin_tenant_context(tenant) as ctx:
        ctx.register_run(run_id, tenant)
        for run, owner in ((uuid.uuid4(), tenant), (run_id, uuid.uuid4())):
            with bounded.begin_tenant_context(owner) as other:
                other.register_run(run, owner)  # a wait would end in a timeout error


def test_pg_a_run_registered_during_the_migration_is_stored_once(
    store: PostgresMetadataStore, postgres_url: str, tmp_path: Path
) -> None:
    run_id, only_copied, tenant = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    source = tmp_path / "metadata.db"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        SQLiteMetadataStore(source).bootstrap()
    with sqlite3.connect(source) as conn:
        conn.executemany(
            "INSERT INTO runs (run_id, tenant_id, started_at) VALUES (?, ?, ?)",
            [(str(run), str(tenant), _JANUARY.isoformat()) for run in (run_id, only_copied)],
        )

    def migrate() -> None:
        result = CliRunner().invoke(
            metadata_db_app,
            ["migrate-to-postgres", "--source", str(source), "--target", postgres_url],
        )
        assert result.exit_code == 0, result.output

    with store.begin_tenant_context(tenant) as ctx:
        ctx.register_run(run_id, tenant, started_at=_JUNE)
        finish = _meanwhile(postgres_url, migrate)

    assert finish() == []
    assert _starts(postgres_url, run_id) == [_JUNE]
    assert _starts(postgres_url, only_copied) == [_JANUARY]


def test_pg_a_run_stored_twice_reads_and_deletes_as_one(
    store: PostgresMetadataStore, postgres_url: str
) -> None:
    """Databases can hold such a pair: only an upgrade across v004 removes one."""
    doubled, between, tenant = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with psycopg.connect(postgres_url) as conn:
        for run, start in ((doubled, _JUNE), (doubled, _JANUARY), (between, _JUNE)):
            conn.execute(
                "INSERT INTO runs (run_id, tenant_id, started_at) VALUES (%s, %s, %s)",
                (run, tenant, start),
            )

    with store.begin_tenant_context(tenant) as ctx:
        found = ctx.lookup_run(doubled, tenant)
        assert found is not None and found["started_at"] == _JANUARY

        rows, cursor = ctx.query_runs(tenant)
        assert cursor is None
        assert [(row["run_id"], row["started_at"]) for row in rows] == [
            (between, _JUNE),
            (doubled, _JANUARY),
        ]
        assert set(rows[1]) == set(found)

        walked, cursor = ctx.query_runs(tenant, limit=1)
        while cursor:
            page, cursor = ctx.query_runs(tenant, limit=1, cursor=cursor)
            walked += page
        assert walked == rows

        assert ctx.delete_run(doubled, tenant) == 1
        assert ctx.lookup_run(doubled, tenant) is None
        assert ctx.delete_run(doubled, tenant) == 0
