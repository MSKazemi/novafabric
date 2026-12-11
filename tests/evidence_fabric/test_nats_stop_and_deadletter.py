"""NATS consumer: stop() lets an in-flight batch settle; nak-ed retries are not dead-lettered.

``stop()`` cancelled the pull task at once. When that landed in the await on
``run_in_executor``, the executor thread still inserted the rows, but the messages
were never acked, so JetStream redelivered them after the ack wait and they were
inserted again. ``stop()`` now waits ``_STOP_GRACE_SECONDS`` for the loop to finish
its batch, like ``EventQueueConsumer.stop()``.

A fetched event whose ingest failed was nak-ed (it will be retried) and also
dead-lettered, so every retry during a sink outage appended another copy: the bounded
list filled with events that later succeeded, and the events redelivery can never
fix were dropped once it was full. Only settled failures are dead-lettered now.
"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("nats")

from novafabric.evidence_fabric import nats_consumer as nc  # noqa: E402

_EVENT: dict[str, Any] = {"event_type": "model_call", "run_id": "r1"}


def _consumer(accumulator: Any) -> nc.NATSJetStreamConsumer:
    return nc.NATSJetStreamConsumer(accumulator=accumulator, batch_size=10, fetch_timeout=0.01)


def _msg(payload: bytes) -> MagicMock:
    msg = MagicMock()
    msg.data = payload
    msg.ack = AsyncMock(return_value=None)
    msg.nak = AsyncMock(return_value=None)
    return msg


def _fetch_once(msgs: list[Any]) -> Any:
    calls = {"n": 0}

    async def fake_fetch(batch: int, timeout: float) -> list[Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            return msgs
        raise RuntimeError("timeout")

    return fake_fetch


def _blocking_accumulator() -> tuple[MagicMock, threading.Event, threading.Event]:
    """An accumulator whose capsule-event ingest blocks until ``release`` is set."""
    started = threading.Event()
    release = threading.Event()
    acc = MagicMock()

    def slow_ingest(events: list[dict[str, Any]]) -> None:
        started.set()
        release.wait(timeout=10.0)

    acc.ingest_capsule_events.side_effect = slow_ingest
    return acc, started, release


async def _wait_for(flag: threading.Event, timeout: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not flag.is_set() and loop.time() < deadline:
        await asyncio.sleep(0.005)
    assert flag.is_set(), "the ingest never started"


# ---------------------------------------------------------------------------
# (a) stop() during an in-flight ingest
# ---------------------------------------------------------------------------


def test_stop_waits_for_the_in_flight_batch_and_acks_it() -> None:
    acc, started, release = _blocking_accumulator()
    consumer = _consumer(acc)
    msg = _msg(json.dumps(_EVENT).encode())
    consumer._sub = MagicMock(fetch=_fetch_once([msg]))
    consumer._running = True

    async def scenario() -> None:
        consumer._task = asyncio.create_task(consumer._drain_loop())
        await _wait_for(started)
        # The executor thread is mid-insert when stop() is called.
        asyncio.get_running_loop().call_later(0.1, release.set)
        await consumer.stop()

    try:
        asyncio.run(scenario())
    finally:
        release.set()

    acc.ingest_capsule_events.assert_called_once()
    msg.ack.assert_awaited_once()
    msg.nak.assert_not_awaited()
    assert consumer._task is None
    assert consumer.stats["processed"] == 1


def test_stop_cancels_after_the_grace_period_and_leaves_the_message_unacked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nc, "_STOP_GRACE_SECONDS", 0.05)
    acc, started, release = _blocking_accumulator()
    consumer = _consumer(acc)
    msg = _msg(json.dumps(_EVENT).encode())
    consumer._sub = MagicMock(fetch=_fetch_once([msg]))
    consumer._running = True

    async def scenario() -> None:
        consumer._task = asyncio.create_task(consumer._drain_loop())
        await _wait_for(started)
        await consumer.stop()  # the ingest never finishes within the grace
        release.set()

    try:
        asyncio.run(scenario())
    finally:
        release.set()

    # Cancellation is the last resort: never acked, so JetStream redelivers it.
    msg.ack.assert_not_awaited()
    assert consumer._task is None


def test_stop_with_an_idle_loop_returns_promptly() -> None:
    consumer = _consumer(MagicMock())
    consumer._sub = MagicMock(fetch=AsyncMock(side_effect=RuntimeError("timeout")))
    consumer._running = True

    async def scenario() -> float:
        consumer._task = asyncio.create_task(consumer._drain_loop())
        await asyncio.sleep(0.02)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await consumer.stop()
        return loop.time() - t0

    elapsed = asyncio.run(scenario())
    assert elapsed < nc._STOP_GRACE_SECONDS
    assert consumer._running is False


# ---------------------------------------------------------------------------
# (b) a nak-ed retry is not dead-lettered
# ---------------------------------------------------------------------------


def test_redelivered_failures_during_an_outage_do_not_fill_the_dead_letter_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nc, "_REDELIVERY_BACKOFF_S", 0.0)
    acc = MagicMock()
    acc.ingest_capsule_events.side_effect = RuntimeError("clickhouse down")
    consumer = _consumer(acc)
    deliveries = [_msg(json.dumps(_EVENT).encode()) for _ in range(3)]
    batches = iter([[m] for m in deliveries])

    async def fake_fetch(batch: int, timeout: float) -> list[Any]:
        try:
            return next(batches)
        except StopIteration:
            raise RuntimeError("timeout") from None

    consumer._sub = MagicMock(fetch=fake_fetch)
    consumer._running = True

    async def scenario() -> None:
        task = asyncio.create_task(consumer._drain_loop())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10.0
        while not all(m.nak.await_count for m in deliveries) and loop.time() < deadline:
            await asyncio.sleep(0.01)
        consumer._running = False
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(scenario())

    for m in deliveries:
        m.nak.assert_awaited_once()
        m.ack.assert_not_awaited()
    assert consumer.stats["errors"] == 3
    assert consumer.dead_letter_count == 0


def test_a_redeliverable_batch_dead_letters_only_what_redelivery_cannot_fix() -> None:
    acc = MagicMock()
    acc.ingest_capsule_events.side_effect = RuntimeError("down")
    acc.ingest_edges.side_effect = RuntimeError("down")
    consumer = _consumer(acc)
    edge = {"event_type": "lineage_edge", "from_ref": "a", "to_ref": "b", "edge_type": "x"}
    raws = [
        json.dumps(_EVENT).encode(),
        json.dumps(edge).encode(),
        b"{not json",
        json.dumps({**_EVENT, "tokens_in": "abc"}).encode(),
    ]

    flags = asyncio.run(consumer._process_raw(raws, redeliverable=True))

    assert flags == [False, False, True, True]
    errors = sorted(str(e["_error"]) for e in consumer._dead_letter)
    assert errors == ["invalid_field:tokens_in", "json_decode_error"]


def test_an_injected_event_whose_ingest_failed_is_still_dead_lettered() -> None:
    # put() has no broker behind it to retry a failure: dead-lettering is its only record.
    acc = MagicMock()
    acc.ingest_capsule_events.side_effect = RuntimeError("down")
    consumer = _consumer(acc)

    flags = asyncio.run(consumer._process_raw([json.dumps(_EVENT).encode()]))

    assert flags == [False]
    assert consumer.dead_letter_count == 1
    assert consumer._dead_letter[0]["_error"] == "down"
    assert json.loads(consumer._dead_letter[0]["_raw"]) == _EVENT
