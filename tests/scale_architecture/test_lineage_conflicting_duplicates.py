"""Two different lineage events under one event_id: the second is skipped, never silently.

Dropping it is right (the id is the identity), but it was logged like a redelivery, at
DEBUG, so an event whose producer reused an id disappeared without a word.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from novafabric.lineage.consumer import LineageConsumer

from .test_lineage_consumer_ack_after_flush import _Run
from .test_lineage_consumer_nats import _make_event

_FIRST: dict[str, Any] = {
    "event_id": "01A", "event_type": "ArtifactProduced", "run_id": "r1", "artifact_id": "a1",
}


def _consumer() -> LineageConsumer:
    return LineageConsumer(nats_url="nats://mocked:4222")


def test_a_different_event_under_a_seen_id_is_warned_about_and_counted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    consumer = _consumer()
    other = {**_FIRST, "run_id": "r2", "artifact_id": "secret-artifact"}

    with caplog.at_level(logging.WARNING):
        edges = asyncio.run(consumer.run_once([_FIRST, other]))

    assert [edge["src"] for edge in edges] == ["r1"]
    assert consumer.conflicting_duplicates == 1
    [message] = [m for m in caplog.messages if "01A" in m]
    assert "r2" in message
    assert "secret-artifact" not in message


def test_a_redelivery_is_no_conflict(caplog: pytest.LogCaptureFixture) -> None:
    consumer = _consumer()
    reordered = dict(reversed(_FIRST.items()))

    with caplog.at_level(logging.WARNING):
        asyncio.run(consumer.run_once([_FIRST]))
        assert asyncio.run(consumer.run_once([dict(_FIRST), reordered])) == []

    assert consumer.conflicting_duplicates == 0
    assert not [m for m in caplog.messages if "01A" in m]


def test_the_comparison_survives_a_failed_flush() -> None:
    """n0 is written alone after the batch failed; its id must keep its digest."""
    event = _make_event(0)
    run = _Run([[event], [{**event, "extra": 1}], [event]], fail_flushes=1)

    log = run.go(flush_batch_size=1, flush_interval_s=999)

    assert log == [
        "fetch", "failed:n0", "flush:n0", "ack:n0", "fetch", "ack:n0", "fetch", "ack:n0",
    ]
    assert run.consumer.conflicting_duplicates == 1


def test_a_non_object_event_is_logged_without_its_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    consumer = _consumer()

    with caplog.at_level(logging.WARNING):
        asyncio.run(consumer.run_once(["a prompt"]))  # type: ignore[list-item]

    assert consumer.malformed_events == 1
    assert "a prompt" not in caplog.text


def test_an_undecodable_message_is_counted() -> None:
    run = _Run([[_make_event(0)]])
    good = run._msg

    def _msg(event: dict[str, Any]) -> Any:
        msg = good(event)
        msg.data = b"{not json"
        return msg

    run._msg = _msg  # type: ignore[method-assign]

    assert run.go(flush_batch_size=1, flush_interval_s=999) == ["fetch", "ack:n0"]
    assert run.consumer.malformed_events == 1
