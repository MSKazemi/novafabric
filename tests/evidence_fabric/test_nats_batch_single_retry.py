"""NATS consumer: one poison event no longer dead-letters its batch-mates.

The accumulator ingests each event type as one group, and one failing event fails the
whole group. Every message of the group was then settled by its own delivery count, so
batch-mates that had reached ``max_deliver`` were dead-lettered and ``term()``-ed along
with the poison event, although they would have ingested on their own. Now a failed
group of more than one message is retried one message at a time: the ones that ingest
alone are acked, and only the ones that fail alone are nak-ed or dead-lettered.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("nats")

from novafabric.evidence_fabric import nats_consumer as nc  # noqa: E402

_POISON_RUN = "poison"


@pytest.fixture(autouse=True)
def _no_env_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVA_NATS_MAX_DELIVER", raising=False)


def _event(run_id: str) -> dict[str, Any]:
    return {"event_type": "model_call", "run_id": run_id}


def _poison_accumulator() -> MagicMock:
    """Fails any group that contains the poison event, like a NOT NULL violation."""

    def ingest(events: list[dict[str, Any]]) -> None:
        if any(e.get("run_id") == _POISON_RUN for e in events):
            raise RuntimeError("poison row")

    acc = MagicMock()
    acc.ingest_capsule_events.side_effect = ingest
    acc.ingest_edges.side_effect = ingest
    return acc


def _consumer(accumulator: Any, **kwargs: Any) -> nc.NATSJetStreamConsumer:
    return nc.NATSJetStreamConsumer(
        accumulator=accumulator, batch_size=10, fetch_timeout=0.01, **kwargs
    )


def _msg(delivered: int | None, run_id: str) -> MagicMock:
    msg = MagicMock()
    msg.data = json.dumps(_event(run_id)).encode()
    msg.metadata = SimpleNamespace(num_delivered=delivered)
    msg.ack = AsyncMock(return_value=None)
    msg.nak = AsyncMock(return_value=None)
    msg.term = AsyncMock(return_value=None)
    msg.in_progress = AsyncMock(return_value=None)
    return msg


def _settle(consumer: nc.NATSJetStreamConsumer, msgs: list[MagicMock]) -> bool:
    """The drain loop's path for one fetched batch."""

    async def scenario() -> bool:
        settled = await consumer._ingest_fetched([m.data for m in msgs], msgs)
        return await consumer._settle_fetched(msgs, settled)

    return asyncio.run(scenario())


def test_one_poison_event_at_the_bound_dead_letters_only_itself() -> None:
    consumer = _consumer(_poison_accumulator(), max_deliver=3)
    good_a = _msg(delivered=3, run_id="a")
    poison = _msg(delivered=3, run_id=_POISON_RUN)
    good_b = _msg(delivered=3, run_id="b")

    retry = _settle(consumer, [good_a, poison, good_b])

    assert retry is False
    for good in (good_a, good_b):
        good.ack.assert_awaited_once()
        good.term.assert_not_awaited()
        good.nak.assert_not_awaited()
    poison.term.assert_awaited_once()
    poison.ack.assert_not_awaited()
    assert consumer.dead_letter_count == 1
    record = consumer._dead_letter[0]
    assert record["_error"] == "max_deliver_reached"
    assert json.loads(record["_raw"])["run_id"] == _POISON_RUN
    assert consumer.stats["processed"] == 2
    assert consumer.stats["errors"] == 1


def test_one_poison_event_below_the_bound_is_nak_ed_alone() -> None:
    consumer = _consumer(_poison_accumulator(), max_deliver=5)
    good = _msg(delivered=2, run_id="a")
    poison = _msg(delivered=2, run_id=_POISON_RUN)

    retry = _settle(consumer, [good, poison])

    assert retry is True
    good.ack.assert_awaited_once()
    good.nak.assert_not_awaited()
    poison.nak.assert_awaited_once_with(delay=nc._nak_delay(2))
    assert consumer.dead_letter_count == 0


def test_a_transient_group_failure_is_retried_and_every_message_acked() -> None:
    acc = MagicMock()
    calls = {"n": 0}

    def flaky(events: list[dict[str, Any]]) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("sink restarting")

    acc.ingest_capsule_events.side_effect = flaky
    consumer = _consumer(acc, max_deliver=3)
    msgs = [_msg(delivered=3, run_id=r) for r in ("a", "b", "c")]

    retry = _settle(consumer, msgs)

    assert retry is False
    for m in msgs:
        m.ack.assert_awaited_once()
        m.term.assert_not_awaited()
        m.nak.assert_not_awaited()
    assert consumer.dead_letter_count == 0
    assert consumer.stats["processed"] == 3
    assert consumer.stats["errors"] == 0


def test_the_single_message_path_is_not_retried() -> None:
    acc = _poison_accumulator()
    consumer = _consumer(acc, max_deliver=3)
    poison = _msg(delivered=3, run_id=_POISON_RUN)

    _settle(consumer, [poison])

    assert acc.ingest_capsule_events.call_count == 1
    poison.term.assert_awaited_once()
    assert consumer.dead_letter_count == 1
    assert consumer.stats["errors"] == 1


def test_the_per_message_retry_is_bounded_by_the_batch() -> None:
    """A sink failing every ingest: one group ingest plus one ingest per message, no more.

    RuntimeError is not a connection-class error, so the sink-down short-circuit
    (test_nats_retry_in_progress.py) does not apply and every message is retried.
    """
    acc = MagicMock()
    acc.ingest_capsule_events.side_effect = RuntimeError("sink down")
    consumer = _consumer(acc, max_deliver=5)
    msgs = [_msg(delivered=1, run_id=r) for r in ("a", "b", "c")]

    retry = _settle(consumer, msgs)

    assert retry is True
    assert acc.ingest_capsule_events.call_count == 1 + len(msgs)
    for m in msgs:
        m.nak.assert_awaited_once()
        m.ack.assert_not_awaited()
    assert consumer.dead_letter_count == 0
    assert consumer.stats["errors"] == len(msgs)


def test_the_drain_loop_retries_a_failed_group_one_message_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nc, "_REDELIVERY_BACKOFF_S", 0.0)
    consumer = _consumer(_poison_accumulator(), max_deliver=2)
    good = _msg(delivered=2, run_id="a")
    poison = _msg(delivered=2, run_id=_POISON_RUN)
    calls = {"n": 0}

    async def fake_fetch(batch: int, timeout: float) -> list[Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            return [good, poison]
        raise RuntimeError("timeout")

    consumer._sub = MagicMock(fetch=fake_fetch)
    consumer._running = True

    async def scenario() -> None:
        task = asyncio.create_task(consumer._drain_loop())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10.0
        while not poison.term.await_count and loop.time() < deadline:
            await asyncio.sleep(0.01)
        consumer._running = False
        await asyncio.wait_for(task, timeout=10.0)

    asyncio.run(scenario())

    good.ack.assert_awaited_once()
    good.term.assert_not_awaited()
    poison.term.assert_awaited_once()
    assert consumer.dead_letter_count == 1
