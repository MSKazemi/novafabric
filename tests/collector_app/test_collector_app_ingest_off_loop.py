"""``POST /capsule`` runs the accumulator write off the event loop, one write at a time.

The defect: the async route called the accumulator's synchronous ``ingest_events`` /
``ingest_capsule_events`` directly. A ClickHouse insert is a blocking network round
trip, so while one batch was being written the event loop served nobody: not the next
batch, not the auth check, not ``GET /health`` -- a slow or unreachable ClickHouse made
the liveness probe fail with it. The write now runs in a worker thread, under one lock
so two writes never overlap (an accumulator is not assumed to be thread-safe).

Each test bounds its waits, so a regression fails instead of hanging.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from novafabric.collector_app.app import create_collector_app

WAIT_S = 10.0


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVA_COLLECTOR_TOKEN", raising=False)
    monkeypatch.delenv("NOVA_COLLECTOR_TENANT", raising=False)


def _payload() -> dict[str, Any]:
    return {"capsule_id": "cap-1", "events": [{"event_type": "llm_call"}]}


def _local(app: Any) -> TestClient:
    return TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8090")


class _BlockingAccumulator:
    """Holds each write until :attr:`release` is set (or ``WAIT_S`` passes)."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.calls = 0
        self.active = 0
        self.max_active = 0
        self._count_lock = threading.Lock()

    def ingest_capsule_events(self, events: list[dict[str, Any]]) -> int:
        with self._count_lock:
            self.calls += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        self.entered.set()
        self.release.wait(WAIT_S)
        with self._count_lock:
            self.active -= 1
        self.finished.set()
        return len(events)


def test_the_write_does_not_run_on_the_event_loop() -> None:
    seen: dict[str, bool] = {}

    def ingest(events: list[dict[str, Any]]) -> int:
        try:
            asyncio.get_running_loop()
            seen["on_loop"] = True
        except RuntimeError:
            seen["on_loop"] = False
        return len(events)

    acc = MagicMock(spec=["ingest_capsule_events"])
    acc.ingest_capsule_events = MagicMock(side_effect=ingest)
    resp = _local(create_collector_app(accumulator=acc)).post("/capsule", json=_payload())
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "ingested": 1}
    assert seen == {"on_loop": False}


def test_health_answers_while_a_write_is_in_progress() -> None:
    """The attack surface: a backend that hangs. /health must not hang with it."""
    acc = _BlockingAccumulator()
    results: dict[str, int] = {}
    with _local(create_collector_app(accumulator=acc)) as client:
        poster = threading.Thread(
            target=lambda: results.setdefault(
                "post", client.post("/capsule", json=_payload()).status_code
            )
        )
        poster.start()
        try:
            assert acc.entered.wait(WAIT_S), "the write never started"
            health = client.get("/health")
            # Answered while the write was still held, not after it timed out.
            assert not acc.finished.is_set()
            assert health.status_code == 200
        finally:
            acc.release.set()
            poster.join(WAIT_S)
    assert results == {"post": 200}


def test_two_writes_never_overlap() -> None:
    acc = _BlockingAccumulator()
    statuses: list[int] = []
    with _local(create_collector_app(accumulator=acc)) as client:

        def post() -> None:
            statuses.append(client.post("/capsule", json=_payload()).status_code)

        threads = [threading.Thread(target=post) for _ in range(2)]
        for t in threads:
            t.start()
        try:
            assert acc.entered.wait(WAIT_S)
            time.sleep(0.3)  # give the second request time to (wrongly) enter
            assert acc.calls == 1, "a second write started while the first was running"
        finally:
            acc.release.set()
            for t in threads:
                t.join(WAIT_S)
    assert statuses == [200, 200]
    assert acc.calls == 2
    assert acc.max_active == 1


def test_a_failing_write_is_still_a_500_and_releases_the_lock() -> None:
    """An exception in the worker thread propagates; the next write is not blocked."""
    acc = MagicMock(spec=["ingest_capsule_events"])
    acc.ingest_capsule_events = MagicMock(side_effect=[RuntimeError("backend down"), 1])
    client = TestClient(
        create_collector_app(accumulator=acc),
        client=("127.0.0.1", 50000),
        base_url="http://127.0.0.1:8090",
        raise_server_exceptions=False,
    )
    assert client.post("/capsule", json=_payload()).status_code == 500
    assert client.post("/capsule", json=_payload()).status_code == 200
