"""One event the store can never write must not hold every other message in the batch.

* A string that cannot be encoded as UTF-8 (a lone surrogate such as ``"\\ud800"`` passes
  ``json.loads`` and ``isinstance(str)``) failed the whole Parquet build, so nothing in the
  flush was acked and the batch was redelivered for ever. It is now refused as a malformed
  event, like any other string the flush cannot write.
* When a flush fails, each message is written alone. The ones that write are acked. One
  whose rows cannot be built (``EdgeDataError``) is acked and counted, not redelivered for
  ever. Every other failure leaves its message for redelivery: the store may have come back,
  or gone away, between two writes.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

import pytest

from novafabric.lineage import consumer as consumer_module
from novafabric.lineage.consumer import LineageConsumer

from .test_lineage_consumer_ack_after_flush import _Run
from .test_lineage_consumer_bulk_copy import _make_consumer
from .test_lineage_consumer_nats import _make_event

POISON = {
    "event_id": "p",
    "event_type": "ArtifactProduced",
    "run_id": "poison-run",
    "artifact_id": "art-p",
}


class _SelectiveRun(_Run):
    """Refuses any flush holding the poison run's row, or every flush when ``down``."""

    down = False

    def _flush(self, edges: list[dict[str, Any]], conn: Any) -> int:
        ids = ",".join(e["source_event_id"] for e in edges)
        if self.down:
            self.log.append(f"failed:{ids}")
            raise RuntimeError("kuzu COPY failed")
        if any("poison-run" in (e["src"], e["dst"]) for e in edges):
            self.log.append(f"failed:{ids}")
            raise consumer_module.EdgeDataError("row cannot be built")
        self.log.append(f"flush:{ids}")
        return len(edges)


def _acked(log: list[str]) -> set[str]:
    return {line.removeprefix("ack:") for line in log if line.startswith("ack:")}


@pytest.mark.parametrize(
    "field", ["run_id", "artifact_id", "event_id"], ids=["run_id", "artifact_id", "event_id"]
)
def test_a_string_that_cannot_be_utf8_encoded_is_refused_as_malformed(field: str) -> None:
    event = _make_event(0)
    event[field] = "run-\ud800"
    consumer = LineageConsumer(nats_url="nats://mocked:4222")

    edges = asyncio.run(consumer.run_once([event]))

    assert edges == []
    assert consumer.malformed_events == 1


def test_one_poison_message_does_not_hold_the_good_ones() -> None:
    run = _SelectiveRun([[_make_event(0), POISON, _make_event(2)]])

    log = run.go(flush_batch_size=3, flush_interval_s=999)

    assert "flush:n0" in log and "flush:n2" in log
    assert _acked(log) == {"n0", "p", "n2"}
    assert run.consumer.poison_messages == 1


def test_a_message_nested_too_deeply_to_parse_is_acked_and_skipped() -> None:
    class _Nested(_Run):
        def _msg(self, event: dict[str, Any]) -> MagicMock:
            msg = super()._msg(event)
            if event["event_id"] == "deep":
                msg.data = b"[" * 100_000
            return msg

    run = _Nested([[{"event_id": "deep"}, _make_event(1)]])

    log = run.go(flush_batch_size=1, flush_interval_s=999)

    assert _acked(log) == {"deep", "n1"}
    assert "flush:n1" in log


def test_a_store_that_is_down_acks_nothing() -> None:
    run = _SelectiveRun([[_make_event(0), _make_event(1), _make_event(2)]])
    run.down = True

    log = run.go(flush_batch_size=3, flush_interval_s=999)

    assert _acked(log) == set()
    assert run.consumer.poison_messages == 0


class _DiesAfter(_Run):
    """A store that fails the batch flush, takes one message, then is gone."""

    calls = 0

    def _flush(self, edges: list[dict[str, Any]], conn: Any) -> int:
        self.calls += 1
        ids = ",".join(e["source_event_id"] for e in edges)
        if self.calls != 2:
            self.log.append(f"failed:{ids}")
            raise RuntimeError("kuzu COPY failed")
        self.log.append(f"flush:{ids}")
        return len(edges)


def test_a_poison_message_alone_in_its_flush_is_acked_and_counted() -> None:
    run = _SelectiveRun([[POISON]])

    log = run.go(flush_batch_size=1, flush_interval_s=999)

    assert _acked(log) == {"p"}
    assert run.consumer.poison_messages == 1


def test_a_store_that_recovers_mid_batch_loses_no_event() -> None:
    batch = [_make_event(0), _make_event(1), _make_event(2)]
    # The batch flush and the first message alone fail; n0 then comes again.
    run = _Run([batch, [_make_event(0)], [_make_event(3), _make_event(4)]], fail_flushes=2)

    log = run.go(flush_batch_size=3, flush_interval_s=999)

    assert log.index("flush:n0,n3,n4") < log.index("ack:n0")
    assert run.consumer.poison_messages == 0


def test_a_store_that_fails_after_the_first_message_acks_only_that_one() -> None:
    run = _DiesAfter([[_make_event(0), _make_event(1), _make_event(2)]])

    log = run.go(flush_batch_size=3, flush_interval_s=999)

    assert _acked(log) == {"n0"}
    assert run.consumer.poison_messages == 0


def test_only_a_row_that_cannot_be_built_is_a_data_error() -> None:
    pytest.importorskip("pyarrow")
    edge = {"src": "run-\ud800", "dst": "b", "edge_type": "PRODUCED", "source_event_id": "e"}

    with pytest.raises(consumer_module.EdgeDataError):
        _make_consumer().bulk_insert_edges([edge], MagicMock())

    conn = MagicMock()
    conn.execute.side_effect = ValueError("the store said no")
    with pytest.raises(ValueError, match="the store said no") as caught:
        _make_consumer().bulk_insert_edges([{**edge, "src": "a"}], conn)
    assert not isinstance(caught.value, consumer_module.EdgeDataError)
