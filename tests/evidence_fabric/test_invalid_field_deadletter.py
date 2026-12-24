"""An event whose optional field the accumulators cannot coerce is dead-lettered alone.

``tokens_in: "abc"`` made ``int()`` raise inside ``ingest_capsule_events``, a
non-string ``tenant`` or ``tool_name`` failed the Arrow/ClickHouse string column,
and a token count past the column's range overflowed it, each failing the whole
group. ``invalid_fields`` mirrors those coercions; both consumers dead-letter the
event (NATS: ``invalid_field:<name>``, acked) and ingest the rest of the group.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from novafabric.evidence_fabric._event_fields import invalid_fields
from novafabric.evidence_fabric.queue_consumer import EventQueueConsumer

_EVENT: dict[str, Any] = {"event_type": "model_call", "run_id": "r1"}
_EDGE: dict[str, Any] = {
    "event_type": "lineage_edge",
    "from_ref": "a",
    "to_ref": "b",
    "edge_type": "derived_from",
}


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"tenant": "t"},
        {"tool_name": "search"},
        {"tool_name": None},
        {"tool_name": ""},
        {"tokens_in": 10, "tokens_out": "20", "tokens_total": 30.0},
        {"tokens_in": None, "tokens_out": 0, "tokens_total": None},
        {"tokens_in": 2**31 - 1, "tokens_total": 2**63 - 1},
        {"tokens_in": True},
    ],
)
def test_values_the_accumulators_coerce_are_valid(extra: dict[str, Any]) -> None:
    assert invalid_fields({**_EVENT, **extra}) == []


@pytest.mark.parametrize(
    ("extra", "name"),
    [
        ({"tenant": None}, "tenant"),
        ({"tenant": 7}, "tenant"),
        ({"tool_name": 5}, "tool_name"),
        ({"tool_name": ["x"]}, "tool_name"),
        ({"tokens_in": "abc"}, "tokens_in"),
        ({"tokens_out": [1]}, "tokens_out"),
        ({"tokens_in": "1.5"}, "tokens_in"),
        ({"tokens_in": 2**31}, "tokens_in"),
        ({"tokens_out": float("inf")}, "tokens_out"),
        ({"tokens_total": ""}, "tokens_total"),
        ({"tokens_total": "x"}, "tokens_total"),
        ({"tokens_total": 2**63}, "tokens_total"),
    ],
)
def test_an_uncoercible_value_is_named(extra: dict[str, Any], name: str) -> None:
    assert invalid_fields({**_EVENT, **extra}) == [name]


def test_edges_check_only_tenant() -> None:
    assert invalid_fields({**_EDGE, "tokens_in": "abc", "tool_name": 5}) == []
    assert invalid_fields({**_EDGE, "tenant": 1}) == ["tenant"]


def test_several_bad_fields_are_all_named() -> None:
    bad = {**_EVENT, "tenant": 1, "tokens_in": "x", "tokens_out": "y"}
    assert invalid_fields(bad) == ["tenant", "tokens_in", "tokens_out"]


def test_nats_dead_letters_only_the_invalid_event() -> None:
    pytest.importorskip("nats")
    from novafabric.evidence_fabric import nats_consumer as nc

    acc = MagicMock()
    consumer = nc.NATSJetStreamConsumer(accumulator=acc, batch_size=10, fetch_timeout=0.01)
    bad = {**_EVENT, "tokens_in": "abc"}
    raws = [json.dumps(m).encode() for m in (_EVENT, bad, _EDGE)]

    assert asyncio.run(consumer._process_raw(raws)) == [True, True, True]
    acc.ingest_capsule_events.assert_called_once_with([{**_EVENT, "tenant": "default"}])
    acc.ingest_edges.assert_called_once_with([{**_EDGE, "tenant": "default"}])
    assert consumer.stats["processed"] == 2
    assert [d["_error"] for d in consumer._dead_letter] == ["invalid_field:tokens_in"]
    assert json.loads(consumer._dead_letter[0]["_raw"]) == bad


def test_queue_dead_letters_only_the_invalid_event() -> None:
    acc = MagicMock()
    consumer = EventQueueConsumer(acc, batch_size=10)
    bad = {**_EVENT, "tenant": None}

    async def scenario() -> int:
        for ev in (_EVENT, bad):
            await consumer.publish(ev)
        return await consumer._process_batch()

    assert asyncio.run(scenario()) == 2
    acc.ingest_capsule_events.assert_called_once_with([{**_EVENT, "tenant": "default"}])
    assert consumer.dead_letter == [bad]
