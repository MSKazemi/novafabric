"""A JSON message that is not an object is dead-lettered, not a stuck batch.

``NATSJetStreamConsumer._process_raw`` called ``event.get`` on whatever
``json.loads`` returned. A message such as ``[1, 2]``, ``"x"``, ``7`` or
``null`` is valid JSON, so it passed the decode check and then raised
``AttributeError`` out of ``_process_raw``. The drain loop swallowed it as a
fetch error: no message of the batch was acked or nak-ed, nothing was ingested,
and JetStream redelivered the whole batch, poison message included, after every
ack wait, without end. Such a message is now dead-lettered as
``not_a_json_object`` and acked (no redelivery can fix it), and the rest of the
batch is ingested and acked as usual.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("nats")

from novafabric.evidence_fabric import nats_consumer as nc  # noqa: E402

_NOT_OBJECTS = [b"[1, 2]", b'"model_call"', b"7", b"null", b"true"]


def _consumer(accumulator: Any) -> nc.NATSJetStreamConsumer:
    return nc.NATSJetStreamConsumer(accumulator=accumulator, batch_size=10, fetch_timeout=0.01)


def _msg(payload: bytes) -> MagicMock:
    msg = MagicMock()
    msg.data = payload
    msg.ack = AsyncMock(return_value=None)
    msg.nak = AsyncMock(return_value=None)
    return msg


@pytest.mark.parametrize("payload", _NOT_OBJECTS)
def test_process_raw_dead_letters_a_non_object_and_settles_it(payload: bytes) -> None:
    acc = MagicMock()
    consumer = _consumer(acc)
    flags = asyncio.run(consumer._process_raw([payload]))
    assert flags == [True]
    assert consumer.dead_letter_count == 1
    assert consumer._dead_letter[0] == {
        "_raw": payload.decode(),
        "_error": "not_a_json_object",
    }
    acc.ingest_edges.assert_not_called()
    acc.ingest_capsule_events.assert_not_called()
    assert consumer.stats["processed"] == 0
    assert consumer.stats["errors"] == 0


def test_the_rest_of_the_batch_is_still_ingested() -> None:
    acc = MagicMock()
    consumer = _consumer(acc)
    edge = json.dumps(
        {"event_type": "lineage_edge", "from_ref": "a", "to_ref": "b", "edge_type": "consumed"}
    ).encode()
    event = json.dumps({"event_type": "model_call", "run_id": "r"}).encode()
    flags = asyncio.run(consumer._process_raw([edge, b"[1]", event, b"{bad"]))
    assert flags == [True, True, True, True]
    acc.ingest_edges.assert_called_once()
    acc.ingest_capsule_events.assert_called_once()
    assert consumer.stats["processed"] == 2
    assert [d["_error"] for d in consumer._dead_letter] == [
        "json_decode_error",
        "not_a_json_object",
    ]


def test_a_failed_ingest_beside_a_non_object_is_still_redelivered() -> None:
    acc = MagicMock()
    acc.ingest_capsule_events.side_effect = RuntimeError("sink down")
    consumer = _consumer(acc)
    event = json.dumps({"event_type": "model_call", "run_id": "r"}).encode()
    flags = asyncio.run(consumer._process_raw([b"null", event]))
    assert flags == [True, False]


def test_an_object_event_is_unchanged() -> None:
    acc = MagicMock()
    consumer = _consumer(acc)
    event = json.dumps({"event_type": "model_call", "run_id": "r"}).encode()
    assert asyncio.run(consumer._process_raw([event])) == [True]
    assert consumer.dead_letter_count == 0
    acc.ingest_capsule_events.assert_called_once_with(
        [{"event_type": "model_call", "run_id": "r", "tenant": "default"}]
    )


def test_drain_loop_acks_the_whole_batch_around_a_non_object(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nc, "_REDELIVERY_BACKOFF_S", 0.0)
    acc = MagicMock()
    consumer = _consumer(acc)
    good = _msg(json.dumps({"event_type": "model_call", "run_id": "r"}).encode())
    poison = _msg(b"[1, 2]")
    msgs = [good, poison]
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
    good.ack.assert_awaited_once()
    poison.ack.assert_awaited_once()
    good.nak.assert_not_awaited()
    poison.nak.assert_not_awaited()
    acc.ingest_capsule_events.assert_called_once()
    assert consumer.dead_letter_count == 1


def test_deeply_nested_json_is_dead_lettered_alone() -> None:
    consumer = _consumer(MagicMock())
    good = b'{"run_id":"a","event_type":"model_call"}'
    deep = b"[" * 200_000 + b"]" * 200_000

    settled = asyncio.run(consumer._process_raw([good, deep], redeliverable=True))

    assert settled == [True, True]
    assert consumer.stats["processed"] == 1
    assert consumer.stats["dead_letter"] == 1
