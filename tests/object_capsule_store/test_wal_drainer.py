# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Opt-in background WAL drainer, bounded ticks, backoff and backlog count."""

from __future__ import annotations

import hashlib
import math
import random
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

import pytest

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.client import ObjectCapsuleStore
from novafabric.object_capsule_store.exceptions import (
    NovaSealUnavailable,
    WalDrainerAlreadyRunning,
)
from novafabric.object_capsule_store.local_wal import LocalWal
from novafabric.object_capsule_store.models import ReceiptStatus
from novafabric.object_capsule_store.novaseal_client import NovaSealClient, NovaSealLeaf
from novafabric.object_capsule_store.wal_drainer import (
    DrainResult,
    WalDrainer,
    age_seconds,
    backoff_delay,
    register_wal_signature_gauges,
)


def _capsule(seed: int) -> bytes:
    return hashlib.sha256(seed.to_bytes(8, "big")).digest() * 8


class _CountingUnavailable:
    """NovaSeal stand-in that is always down and counts sign attempts."""

    def __init__(self) -> None:
        self.calls = 0

    def sign(self, capsule_sha256: str) -> NovaSealLeaf:
        self.calls += 1
        raise NovaSealUnavailable("down for the test")


class _SlowSigner:
    """Delegates to a working client after a short sleep, to widen race windows."""

    def __init__(self, inner: NovaSealClient, delay_s: float = 0.01) -> None:
        self._inner = inner
        self._delay_s = delay_s

    def sign(self, capsule_sha256: str) -> NovaSealLeaf:
        time.sleep(self._delay_s)
        return self._inner.sign(capsule_sha256)


class _UpperBound(random.Random):
    """rng whose uniform() returns the ceiling, so backoff growth is exact."""

    def uniform(self, a: float, b: float) -> float:
        return b


def _store_with_pending(
    adapter: InMemoryWormAdapter, wal: LocalWal, n: int, run_id: str = "r"
) -> ObjectCapsuleStore:
    """A store whose WAL holds *n* PENDING_SIGNATURE capsules (NovaSeal down)."""
    store = ObjectCapsuleStore(
        adapter=adapter,
        novaseal_client=_CountingUnavailable(),  # type: ignore[arg-type]
        wal=wal,
        retention_days=365,
    )
    for i in range(n):
        receipt = store.put_capsule(tenant="t", run_id=run_id, content_bytes=_capsule(i))
        assert receipt.status == ReceiptStatus.PENDING_SIGNATURE
    return store


def _wait_until(predicate: Callable[[], bool], timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


# ---------------------------------------------------------------------------
# start / stop
# ---------------------------------------------------------------------------


def test_start_drains_at_once_and_stop_is_prompt(
    mem_adapter: InMemoryWormAdapter,
    mem_wal: LocalWal,
    mock_novaseal_client: NovaSealClient,
) -> None:
    store = _store_with_pending(mem_adapter, mem_wal, 3)
    assert store.list_capsules("t", "r") == []
    store._novaseal = mock_novaseal_client  # NovaSeal is back

    # A one-hour interval: only the immediate first tick can drain within 5 s.
    drainer = store.start_wal_drainer(interval_s=3600.0, max_backoff_s=3600.0)
    try:
        assert _wait_until(lambda: store.pending_signature_count() == 0)
        assert len(store.list_capsules("t", "r")) == 3
        assert drainer.running
    finally:
        started = time.monotonic()
        stopped = store.stop_wal_drainer(timeout=5.0)
        elapsed = time.monotonic() - started

    assert stopped is True
    assert not drainer.running
    # The thread sleeps on an Event that stop() sets: it must not sit out the hour.
    assert elapsed < 2.0


def test_stop_without_start_is_a_no_op(store: ObjectCapsuleStore) -> None:
    assert store.stop_wal_drainer() is True


def test_starting_twice_raises_and_restart_after_stop_works(
    store: ObjectCapsuleStore,
) -> None:
    store.start_wal_drainer(interval_s=3600.0, max_backoff_s=3600.0)
    try:
        with pytest.raises(WalDrainerAlreadyRunning):
            store.start_wal_drainer(interval_s=1.0)
    finally:
        assert store.stop_wal_drainer() is True

    second = store.start_wal_drainer(interval_s=3600.0, max_backoff_s=3600.0)
    try:
        assert second.running
    finally:
        assert store.stop_wal_drainer() is True


def test_a_drainer_is_not_restartable() -> None:
    drainer = WalDrainer(lambda limit, should_stop: DrainResult(0, 0), interval_s=3600.0,
                         max_backoff_s=3600.0)
    drainer.start()
    assert drainer.stop(timeout=5.0) is True
    with pytest.raises(RuntimeError):
        drainer.start()


def test_constructing_a_store_starts_no_drainer(store: ObjectCapsuleStore) -> None:
    assert store._drainer is None
    assert not any(t.name == "nova-ocs-wal-drainer" for t in threading.enumerate())


# ---------------------------------------------------------------------------
# backoff
# ---------------------------------------------------------------------------


def test_backoff_grows_on_failed_ticks_and_resets_on_success() -> None:
    script = [
        DrainResult(attempted=2, drained=0),
        DrainResult(attempted=2, drained=0),
        DrainResult(attempted=2, drained=0),
        DrainResult(attempted=2, drained=1),
    ]
    calls: list[int] = []

    def drain(limit: int, should_stop: object) -> DrainResult:
        calls.append(limit)
        return script.pop(0)

    drainer = WalDrainer(drain, interval_s=1.0, max_per_tick=7, max_backoff_s=600.0,
                         rng=_UpperBound())
    assert drainer.tick() == 2.0
    assert drainer.consecutive_failures == 1
    assert drainer.tick() == 4.0
    assert drainer.tick() == 8.0
    assert drainer.consecutive_failures == 3
    assert drainer.tick() == 1.0  # a row drained: back to the plain interval
    assert drainer.consecutive_failures == 0
    assert calls == [7, 7, 7, 7]


def test_backoff_is_capped_and_never_below_the_interval() -> None:
    drainer = WalDrainer(lambda limit, s: DrainResult(5, 0), interval_s=2.0,
                         max_per_tick=5, max_backoff_s=60.0, rng=random.Random(1234))
    waits = [drainer.tick() for _ in range(100)]
    assert all(2.0 <= w <= 60.0 for w in waits)
    assert drainer.consecutive_failures <= 32  # the counter itself is bounded

    capped = WalDrainer(lambda limit, s: DrainResult(5, 0), interval_s=2.0,
                        max_per_tick=5, max_backoff_s=60.0, rng=_UpperBound())
    assert [capped.tick() for _ in range(8)][-1] == 60.0


def test_a_raising_drain_counts_as_a_failure_and_the_tick_does_not_raise() -> None:
    def broken(limit: int, should_stop: object) -> DrainResult:
        raise OSError("WAL disk went away")

    drainer = WalDrainer(broken, interval_s=1.0, max_backoff_s=10.0, rng=_UpperBound())
    assert drainer.tick() == 2.0
    assert drainer.consecutive_failures == 1


def test_an_empty_wal_is_not_a_failure() -> None:
    drainer = WalDrainer(lambda limit, s: DrainResult(0, 0), interval_s=3.0,
                         max_backoff_s=30.0, rng=_UpperBound())
    assert drainer.tick() == 3.0
    assert drainer.consecutive_failures == 0


def test_backoff_on_a_real_store_resets_when_novaseal_returns(
    mem_adapter: InMemoryWormAdapter,
    mem_wal: LocalWal,
    mock_novaseal_client: NovaSealClient,
) -> None:
    store = _store_with_pending(mem_adapter, mem_wal, 2)
    drainer = WalDrainer(store._drainer_tick, interval_s=1.0, max_backoff_s=600.0,
                         rng=_UpperBound())
    drainer.tick()
    drainer.tick()
    assert drainer.consecutive_failures == 2
    assert store.pending_signature_count() == 2

    store._novaseal = mock_novaseal_client
    assert drainer.tick() == 1.0
    assert drainer.consecutive_failures == 0
    assert store.pending_signature_count() == 0


def test_backoff_delay_without_failures_is_the_interval() -> None:
    assert backoff_delay(0, interval_s=5.0, max_backoff_s=50.0, rng=random.Random()) == 5.0


# ---------------------------------------------------------------------------
# batch bound
# ---------------------------------------------------------------------------


def test_each_tick_drains_at_most_max_per_tick(
    mem_adapter: InMemoryWormAdapter,
    mem_wal: LocalWal,
    mock_novaseal_client: NovaSealClient,
) -> None:
    store = _store_with_pending(mem_adapter, mem_wal, 7)
    store._novaseal = mock_novaseal_client
    drainer = WalDrainer(store._drainer_tick, interval_s=1.0, max_per_tick=3)

    drainer.tick()
    assert store.pending_signature_count() == 4
    drainer.tick()
    assert store.pending_signature_count() == 1
    drainer.tick()
    assert store.pending_signature_count() == 0
    assert len(store.list_capsules("t", "r")) == 7


def test_a_tick_stops_at_the_first_unavailable(
    mem_adapter: InMemoryWormAdapter, mem_wal: LocalWal
) -> None:
    store = _store_with_pending(mem_adapter, mem_wal, 5)
    down = _CountingUnavailable()
    store._novaseal = down  # type: ignore[assignment]

    result = store._drainer_tick(100, lambda: False)

    assert result == DrainResult(attempted=1, drained=0)
    assert down.calls == 1
    # A manual drain_wal() keeps its old behaviour: it tries every row.
    assert store.drain_wal() == 0
    assert down.calls == 1 + 5


def test_drain_wal_limit(
    mem_adapter: InMemoryWormAdapter,
    mem_wal: LocalWal,
    mock_novaseal_client: NovaSealClient,
) -> None:
    store = _store_with_pending(mem_adapter, mem_wal, 4)
    store._novaseal = mock_novaseal_client
    assert store.drain_wal(limit=3) == 3
    assert store.pending_signature_count() == 1
    assert store.drain_wal() == 1


def test_should_stop_ends_a_tick_before_the_next_row(
    mem_adapter: InMemoryWormAdapter,
    mem_wal: LocalWal,
    mock_novaseal_client: NovaSealClient,
) -> None:
    store = _store_with_pending(mem_adapter, mem_wal, 3)
    store._novaseal = mock_novaseal_client
    assert store._drainer_tick(100, lambda: True) == DrainResult(attempted=0, drained=0)
    assert store.pending_signature_count() == 3


def test_concurrent_drains_never_sign_a_row_twice(
    mem_adapter: InMemoryWormAdapter,
    mem_wal: LocalWal,
    mock_novaseal_client: NovaSealClient,
) -> None:
    store = _store_with_pending(mem_adapter, mem_wal, 5)
    store._novaseal = _SlowSigner(mock_novaseal_client)  # type: ignore[assignment]
    totals: list[int] = []

    def drain() -> None:
        totals.append(store.drain_wal())

    threads = [threading.Thread(target=drain) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10.0)

    assert sorted(totals) == [0, 5]
    assert len(store.list_capsules("t", "r")) == 5


# ---------------------------------------------------------------------------
# pending count and age
# ---------------------------------------------------------------------------


def test_pending_signature_count_matches_the_wal(
    mem_adapter: InMemoryWormAdapter,
    mem_wal: LocalWal,
    mock_novaseal_client: NovaSealClient,
) -> None:
    store = _store_with_pending(mem_adapter, mem_wal, 4)
    assert store.pending_signature_count() == mem_wal.pending_count() == 4

    first_row = mem_wal.pending_entries(limit=1)[0][0]
    mem_wal.mark_poisoned(first_row)  # dead-lettered rows are not "pending"
    assert store.pending_signature_count() == mem_wal.pending_count() == 3

    store._novaseal = mock_novaseal_client
    store.drain_wal()
    assert store.pending_signature_count() == mem_wal.pending_count() == 0


def test_oldest_pending_age(
    mem_adapter: InMemoryWormAdapter,
    mem_wal: LocalWal,
    mock_novaseal_client: NovaSealClient,
) -> None:
    store = ObjectCapsuleStore(
        adapter=mem_adapter, novaseal_client=mock_novaseal_client, wal=mem_wal
    )
    assert store.oldest_pending_age_s() is None

    store = _store_with_pending(mem_adapter, mem_wal, 2)
    age = store.oldest_pending_age_s()
    assert age is not None and 0.0 <= age < 60.0


def test_age_seconds_is_never_negative_and_reads_naive_as_utc() -> None:
    now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
    assert age_seconds((now - timedelta(seconds=90)).isoformat(), now) == 90.0
    assert age_seconds("2026-12-11T11:59:00", now) == 60.0
    assert age_seconds((now + timedelta(seconds=5)).isoformat(), now) == 0.0


def test_pending_entries_limit_is_validated(mem_wal: LocalWal) -> None:
    with pytest.raises(ValueError):
        mem_wal.pending_entries(limit=0)


def test_a_pending_capsule_is_never_readable_as_committed(
    mem_adapter: InMemoryWormAdapter, mem_wal: LocalWal
) -> None:
    store = _store_with_pending(mem_adapter, mem_wal, 1)
    uri = mem_wal.pending_entries()[0][1].capsule_uri
    assert store.list_capsules("t", "r") == []
    with pytest.raises(KeyError):
        store.get_capsule("t", "r", uri)


# ---------------------------------------------------------------------------
# argument validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"interval_s": 0.0},
        {"interval_s": -1.0},
        {"interval_s": math.inf},
        {"max_per_tick": 0},
        {"max_per_tick": True},
        {"interval_s": 10.0, "max_backoff_s": 5.0},
        {"max_backoff_s": math.nan},
    ],
)
def test_bad_drainer_arguments_raise_before_any_thread_starts(
    store: ObjectCapsuleStore, kwargs: dict[str, object]
) -> None:
    with pytest.raises(ValueError):
        store.start_wal_drainer(**kwargs)  # type: ignore[arg-type]
    assert store._drainer is None


def test_drain_wal_rejects_a_zero_limit(store: ObjectCapsuleStore) -> None:
    with pytest.raises(ValueError):
        store.drain_wal(limit=0)


# ---------------------------------------------------------------------------
# Prometheus gauges
# ---------------------------------------------------------------------------


def test_gauges_report_the_backlog_at_scrape_time(
    mem_adapter: InMemoryWormAdapter,
    mem_wal: LocalWal,
    mock_novaseal_client: NovaSealClient,
) -> None:
    prometheus_client = pytest.importorskip("prometheus_client")
    store = _store_with_pending(mem_adapter, mem_wal, 2)
    registry = prometheus_client.CollectorRegistry()
    register_wal_signature_gauges(store, registry)

    assert registry.get_sample_value("nova_object_store_pending_signatures") == 2.0
    oldest = registry.get_sample_value("nova_object_store_oldest_pending_signature_seconds")
    assert oldest is not None and oldest >= 0.0

    store._novaseal = mock_novaseal_client
    store.drain_wal()
    assert registry.get_sample_value("nova_object_store_pending_signatures") == 0.0
    assert (
        registry.get_sample_value("nova_object_store_oldest_pending_signature_seconds") == 0.0
    )


def test_an_unreadable_wal_scrapes_as_nan_not_zero() -> None:
    prometheus_client = pytest.importorskip("prometheus_client")

    class Broken:
        def pending_signature_count(self) -> int:
            raise OSError("disk gone")

        def oldest_pending_age_s(self) -> float | None:
            raise OSError("disk gone")

    registry = prometheus_client.CollectorRegistry()
    register_wal_signature_gauges(Broken(), registry)
    value = registry.get_sample_value("nova_object_store_pending_signatures")
    assert value is not None and math.isnan(value)
    oldest = registry.get_sample_value("nova_object_store_oldest_pending_signature_seconds")
    assert oldest is not None and math.isnan(oldest)
