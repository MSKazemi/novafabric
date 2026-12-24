"""A malformed event is dead-lettered alone; its batch-mates still land.

Both accumulators index ``from_ref``/``to_ref``/``edge_type`` (edges) and
``run_id``/``event_type`` (capsule events) directly and store them in NOT NULL
text columns. One event without them made the whole ``ingest_*`` call raise:

* ``NATSJetStreamConsumer`` then nak-ed every message of that group, JetStream
  redelivered them together, and the group failed again, without end, while
  each pass added copies to the dead-letter list.
* ``EventQueueConsumer`` dead-lettered every valid event batched with it.

Both consumers now check the required fields first: the malformed event alone
is dead-lettered (and, on NATS, acked), and the rest of its group is ingested.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from novafabric.evidence_fabric._event_fields import (
    CAPSULE_EVENT_REQUIRED_FIELDS,
    EDGE_REQUIRED_FIELDS,
    missing_required_fields,
)
from novafabric.evidence_fabric.queue_consumer import EventQueueConsumer

_EDGE: dict[str, Any] = {
    "event_type": "lineage_edge",
    "from_ref": "a",
    "to_ref": "b",
    "edge_type": "derived_from",
}
_EVENT: dict[str, Any] = {"event_type": "model_call", "run_id": "r1"}


# ---------------------------------------------------------------------------
# missing_required_fields
# ---------------------------------------------------------------------------


def test_well_formed_events_have_nothing_missing() -> None:
    assert missing_required_fields(_EDGE) == []
    assert missing_required_fields(_EVENT) == []
    assert missing_required_fields({**_EVENT, "event_type": "tool_call"}) == []


@pytest.mark.parametrize("key", EDGE_REQUIRED_FIELDS)
def test_an_edge_without_a_required_field_names_it(key: str) -> None:
    edge = {k: v for k, v in _EDGE.items() if k != key}
    assert missing_required_fields(edge) == [key]


@pytest.mark.parametrize("key", CAPSULE_EVENT_REQUIRED_FIELDS)
def test_a_capsule_event_without_a_required_field_names_it(key: str) -> None:
    event = {k: v for k, v in _EVENT.items() if k != key}
    assert missing_required_fields(event) == [key]


@pytest.mark.parametrize("bad", [None, 7, ["r"], {"id": "r"}])
def test_a_non_string_value_counts_as_missing(bad: Any) -> None:
    assert missing_required_fields({**_EVENT, "run_id": bad}) == ["run_id"]
    assert missing_required_fields({**_EDGE, "to_ref": bad}) == ["to_ref"]


def test_an_empty_string_is_present() -> None:
    assert missing_required_fields({**_EVENT, "run_id": ""}) == []


def test_tenant_stays_optional() -> None:
    assert "tenant" not in EDGE_REQUIRED_FIELDS + CAPSULE_EVENT_REQUIRED_FIELDS


# ---------------------------------------------------------------------------
# NATSJetStreamConsumer
# ---------------------------------------------------------------------------


def _nats_consumer(acc: Any) -> Any:
    pytest.importorskip("nats")
    from novafabric.evidence_fabric import nats_consumer as nc

    return nc.NATSJetStreamConsumer(accumulator=acc, batch_size=10, fetch_timeout=0.01)


def test_nats_dead_letters_and_settles_only_the_malformed_event() -> None:
    acc = MagicMock()
    consumer = _nats_consumer(acc)
    bad_event = {"event_type": "model_call"}  # no run_id
    bad_edge = {"event_type": "lineage_edge", "from_ref": "a"}
    raws = [json.dumps(m).encode() for m in (_EDGE, bad_event, _EVENT, bad_edge)]

    flags = asyncio.run(consumer._process_raw(raws))

    assert flags == [True, True, True, True]
    acc.ingest_edges.assert_called_once_with([{**_EDGE, "tenant": "default"}])
    acc.ingest_capsule_events.assert_called_once_with([{**_EVENT, "tenant": "default"}])
    assert consumer.stats["processed"] == 2
    assert consumer.stats["errors"] == 0
    letters = consumer._dead_letter
    assert [d["_error"] for d in letters] == ["missing_required_fields"] * 2
    assert [d["_missing"] for d in letters] == [["run_id"], ["to_ref", "edge_type"]]
    assert json.loads(letters[0]["_raw"]) == bad_event


def test_nats_a_sink_failure_is_still_redelivered() -> None:
    acc = MagicMock()
    acc.ingest_capsule_events.side_effect = RuntimeError("sink down")
    consumer = _nats_consumer(acc)
    raws = [json.dumps({"event_type": "model_call"}).encode(), json.dumps(_EVENT).encode()]
    assert asyncio.run(consumer._process_raw(raws)) == [True, False]


def test_nats_drain_loop_acks_the_malformed_message_and_the_valid_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    consumer = _nats_consumer(MagicMock())
    from novafabric.evidence_fabric import nats_consumer as nc

    monkeypatch.setattr(nc, "_REDELIVERY_BACKOFF_S", 0.0)

    def msg(payload: dict[str, Any]) -> MagicMock:
        m = MagicMock()
        m.data = json.dumps(payload).encode()
        m.ack = AsyncMock(return_value=None)
        m.nak = AsyncMock(return_value=None)
        return m

    msgs = [msg(_EVENT), msg({"event_type": "model_call", "run_id": None})]
    calls = {"n": 0}

    async def fake_fetch(batch: int, timeout: float) -> list[Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            return msgs
        raise asyncio.TimeoutError

    consumer._sub = MagicMock(fetch=fake_fetch)
    consumer._running = True

    async def scenario() -> None:
        task = asyncio.create_task(consumer._drain_loop())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10.0
        while not all(m.ack.await_count or m.nak.await_count for m in msgs):
            if loop.time() > deadline:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        consumer._running = False
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(scenario())
    for m in msgs:
        m.ack.assert_awaited_once()
        m.nak.assert_not_awaited()


# ---------------------------------------------------------------------------
# EventQueueConsumer
# ---------------------------------------------------------------------------


def test_queue_dead_letters_only_the_malformed_event() -> None:
    acc = MagicMock()
    consumer = EventQueueConsumer(acc, batch_size=10)
    bad = {"event_type": "model_call", "tenant": "t"}  # no run_id

    async def scenario() -> int:
        for ev in (_EVENT, bad, _EDGE):
            await consumer.publish(ev)
        return await consumer._process_batch()

    assert asyncio.run(scenario()) == 3
    acc.ingest_capsule_events.assert_called_once_with([{**_EVENT, "tenant": "default"}])
    acc.ingest_edges.assert_called_once_with([{**_EDGE, "tenant": "default"}])
    assert consumer.dead_letter == [bad]
    assert consumer.stats["processed"] == 2
    assert consumer.stats["errors"] == 0


def test_queue_a_batch_of_only_malformed_events_calls_no_sink() -> None:
    acc = MagicMock()
    consumer = EventQueueConsumer(acc, batch_size=10)

    async def scenario() -> int:
        await consumer.publish({"event_type": "lineage_edge"})
        return await consumer._process_batch()

    assert asyncio.run(scenario()) == 1
    acc.ingest_edges.assert_not_called()
    acc.ingest_capsule_events.assert_not_called()
    assert len(consumer.dead_letter) == 1
