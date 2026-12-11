"""Postgres writer-lease parity (ADR-0244 slice 1, testcontainers tier).

Runs the identical behavioral contract as the SQLite twin
(``tests/ha/test_lease.py``) so the two implementations cannot drift, plus a
two-connection race — the case Postgres exists for.
"""

from __future__ import annotations

import threading
import uuid

import pytest

pytest.importorskip("psycopg")

from ha.test_lease import run_db_clock_contract, run_lease_contract  # noqa: E402

from novafabric.ha import LeaseState, PostgresLeaseStore  # noqa: E402


def test_lease_contract_postgres(postgres_url: str) -> None:
    run_lease_contract(PostgresLeaseStore(postgres_url))


def test_expiry_uses_the_database_clock_postgres(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Same contract as the SQLite twin: now() decides expiry, not the node.
    #
    # Order-independent: writer_lease is a single-row table with no lease name,
    # so the test gets its own copy in a private schema (search_path) instead of
    # sharing the session database's row with the contract and race tests. It
    # needs neither to run first, leaves their row untouched, and drops its
    # schema afterwards.
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    schema = f"lease_clock_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        dsn = make_conninfo(postgres_url, options=f"-c search_path={schema}")
        run_db_clock_contract(PostgresLeaseStore(dsn), monkeypatch)
    finally:
        with psycopg.connect(postgres_url, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
            )


def test_concurrent_acquisition_across_connections(postgres_url: str) -> None:
    # A separate store instance per contender — separate connections, the
    # real deployment shape.
    winners: list[LeaseState] = []
    lock = threading.Lock()
    start = threading.Barrier(4)

    def contender(i: int) -> None:
        start.wait()
        got = PostgresLeaseStore(postgres_url).acquire(
            f"race-node-{i}", ttl_seconds=30.0
        )
        if got is not None:
            with lock:
                winners.append(got)

    threads = [threading.Thread(target=contender, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(winners) == 1, f"expected one winner, got {len(winners)}"
