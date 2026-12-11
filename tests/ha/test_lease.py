"""Writer-lease contract (ADR-0244 slice 1) against the SQLite twin.

The Postgres implementation runs the same contract in
``tests/metadata_store/test_writer_lease_postgres.py`` (testcontainers tier),
so the two backends cannot drift behaviorally.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from novafabric.ha import LeaseState, SqliteLeaseStore, WriterLeaseStore
from novafabric.ha import lease as lease_mod


@pytest.fixture()
def store(tmp_path: Path) -> SqliteLeaseStore:
    return SqliteLeaseStore(tmp_path / "lease.db")


def run_lease_contract(store: WriterLeaseStore) -> None:
    """The shared behavioral contract — imported by the Postgres tier too."""
    # Fresh store: nobody holds the lease.
    assert store.current() is None

    # First acquisition wins and mints token 1.
    lease = store.acquire("writer-a", ttl_seconds=30.0)
    assert isinstance(lease, LeaseState)
    assert lease.holder_id == "writer-a"
    assert lease.fencing_token == 1

    # A second node cannot take an unexpired lease.
    assert store.acquire("writer-b", ttl_seconds=30.0) is None

    # Re-acquisition by the holder extends without bumping the token —
    # the writer's identity did not change, so no fence moves.
    again = store.acquire("writer-a", ttl_seconds=30.0)
    assert again is not None and again.fencing_token == 1

    # Renew is holder-guarded.
    assert store.renew("writer-a", ttl_seconds=30.0) is True
    assert store.renew("writer-b", ttl_seconds=30.0) is False

    # Expiry: the lease lapses, takeover succeeds and BUMPS the token —
    # the deposed writer now holds a strictly lower fence.
    assert store.acquire("writer-a", ttl_seconds=-1.0) is not None  # force-expire
    taken = store.acquire("writer-b", ttl_seconds=30.0)
    assert taken is not None
    assert taken.holder_id == "writer-b"
    assert taken.fencing_token == 2

    # The deposed writer can no longer renew — it must halt mutating work.
    assert store.renew("writer-a", ttl_seconds=30.0) is False

    # Clean demotion: release is holder-guarded and reopens the lease.
    assert store.release("writer-a") is False
    assert store.release("writer-b") is True
    reacquired = store.acquire("writer-a", ttl_seconds=30.0)
    assert reacquired is not None and reacquired.fencing_token == 3

    # Leave the lease unheld — the contract must not leak state into
    # whatever shares the store (the Postgres tier reuses one container).
    assert store.release("writer-a") is True


def run_db_clock_contract(store: WriterLeaseStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """Expiry is judged by the database clock, never the node's (ADR-0244 D1).

    Shared with the Postgres tier. Before the fix, ``acquire``/``renew`` read
    ``time.time()``: a node whose clock ran ahead took over a live lease, and one
    whose clock ran behind could neither take over nor be refused correctly.
    """
    real_now = time.time()
    day = 86_400.0

    # A live lease (30 s left by the database clock) held by writer-a.
    held = store.acquire("clock-a", ttl_seconds=30.0)
    assert held is not None and held.holder_id == "clock-a"
    token = held.fencing_token

    # writer-b's clock runs a year fast: by its clock the lease lapsed long
    # ago, but the database says it is live, so there is no takeover.
    # monkeypatch.context(), not undo(): undo() would also revert patches that
    # autouse fixtures made with the same monkeypatch (env isolation).
    with monkeypatch.context() as mp:
        mp.setattr(lease_mod.time, "time", lambda: real_now + 365 * day)
        assert store.acquire("clock-b", ttl_seconds=30.0) is None
        current = store.current()
        assert current is not None
        assert current.holder_id == "clock-a" and current.fencing_token == token
        # The holder's own renewal is likewise judged by the database: still live.
        assert store.renew("clock-a", ttl_seconds=30.0) is True

    # Expire the lease by database time (negative TTL), then give every node a
    # clock a day SLOW. By the slow clock the lease is still live; by the
    # database it has expired, so a takeover succeeds and bumps the fence...
    assert store.acquire("clock-a", ttl_seconds=-1.0) is not None
    with monkeypatch.context() as mp:
        mp.setattr(lease_mod.time, "time", lambda: real_now - day)
        # ...and the lapsed holder cannot renew it on the strength of its slow clock.
        assert store.renew("clock-a", ttl_seconds=30.0) is False
        taken = store.acquire("clock-b", ttl_seconds=30.0)
        assert taken is not None
        assert taken.holder_id == "clock-b"
        assert taken.fencing_token == token + 1

    # expires_at is database time in Unix epoch seconds: ~30 s past the real
    # clock, not offset by any node's skew.
    assert abs(taken.expires_at - (time.time() + 30.0)) < 10.0

    assert store.release("clock-b") is True


def test_lease_contract_sqlite(store: SqliteLeaseStore) -> None:
    run_lease_contract(store)


def test_expiry_uses_the_database_clock_sqlite(
    store: SqliteLeaseStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_db_clock_contract(store, monkeypatch)


def test_a_fast_local_clock_cannot_take_over_a_live_lease(
    store: SqliteLeaseStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert store.acquire("a", ttl_seconds=30.0) is not None
    monkeypatch.setattr(lease_mod.time, "time", lambda: 4_102_444_800.0)  # year 2100
    assert store.acquire("b", ttl_seconds=30.0) is None


def test_zero_ttl_lease_is_immediately_takeable(store: SqliteLeaseStore) -> None:
    # Edge: a lease that expires "now" by the database clock is expired
    # (expires_at <= now), so the next contender wins.
    assert store.acquire("a", ttl_seconds=0.0) is not None
    taken = store.acquire("b", ttl_seconds=30.0)
    assert taken is not None and taken.holder_id == "b"


def test_expired_check_uses_caller_time(store: SqliteLeaseStore) -> None:
    lease = store.acquire("w", ttl_seconds=30.0)
    assert lease is not None
    assert lease.expired(now=time.time() + 60) is True
    assert lease.expired(now=time.time()) is False


def test_concurrent_acquisition_has_one_winner(tmp_path: Path) -> None:
    """N threads race for a fresh lease: exactly one acquires, and the token
    is minted exactly once."""
    store = SqliteLeaseStore(tmp_path / "race.db")
    winners: list[LeaseState] = []
    lock = threading.Lock()
    start = threading.Barrier(8)

    def contender(i: int) -> None:
        start.wait()
        got = store.acquire(f"node-{i}", ttl_seconds=30.0)
        if got is not None:
            with lock:
                winners.append(got)

    threads = [threading.Thread(target=contender, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(winners) == 1, f"expected one winner, got {len(winners)}"
    assert winners[0].fencing_token == 1
    current = store.current()
    assert current is not None and current.holder_id == winners[0].holder_id
