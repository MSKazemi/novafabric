"""NATS consumer: a slow single-retry phase keeps its batch alive and stops on a down sink.

Nothing of a fetched batch is acked until its failed group has been retried one message
at a time. With the sink down, each retry can take a full connect timeout, so the batch
could outlast the JetStream ack wait and be redelivered while still being processed
(duplicate work, delivery counts pushed toward ``max_deliver``). Now every message of
the batch is signalled ``in_progress()`` before each single retry, and once the first
``_SINK_DOWN_AFTER`` retries all fail with the same connection-class error the rest of
the batch is nak-ed without being tried (except a message on its last delivery).
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("nats")

from novafabric.evidence_fabric import nats_consumer as nc  # noqa: E402

_POISON_RUN = "poison"


class OperationalError(Exception):
    """Stands in for clickhouse-connect's / DuckDB's DB-API ``OperationalError``."""


@pytest.fixture(autouse=True)
def _no_env_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVA_NATS_MAX_DELIVER", raising=False)


def _consumer(accumulator: Any, **kwargs: Any) -> nc.NATSJetStreamConsumer:
    return nc.NATSJetStreamConsumer(
        accumulator=accumulator, batch_size=10, fetch_timeout=0.01, **kwargs
    )


def _msg(delivered: int | None, run_id: str, log: list[str] | None = None) -> MagicMock:
    msg = MagicMock()
    msg.data = json.dumps({"event_type": "model_call", "run_id": run_id}).encode()
    msg.metadata = SimpleNamespace(num_delivered=delivered)
    msg.ack = AsyncMock(return_value=None)
    msg.nak = AsyncMock(return_value=None)
    msg.term = AsyncMock(return_value=None)

    async def in_progress() -> None:
        if log is not None:
            log.append(f"progress:{run_id}")

    msg.in_progress = AsyncMock(side_effect=in_progress)
    return msg


def _settle(consumer: nc.NATSJetStreamConsumer, msgs: list[MagicMock]) -> bool:
    """The drain loop's path for one fetched batch."""

    async def scenario() -> bool:
        settled = await consumer._ingest_fetched([m.data for m in msgs], msgs)
        return await consumer._settle_fetched(msgs, settled)

    return asyncio.run(scenario())


def _poison_accumulator(log: list[str] | None = None) -> MagicMock:
    """Fails any group that contains the poison event, like a NOT NULL violation."""

    def ingest(events: list[dict[str, Any]]) -> None:
        if log is not None:
            log.append("ingest:" + ",".join(e["run_id"] for e in events))
        if any(e["run_id"] == _POISON_RUN for e in events):
            raise RuntimeError("poison row")

    acc = MagicMock()
    acc.ingest_capsule_events.side_effect = ingest
    return acc


def _failing_accumulator(*errors: BaseException) -> MagicMock:
    """Raises ``errors`` in turn, one per ingest call, the last one from then on."""
    calls = {"n": 0}

    def ingest(events: list[dict[str, Any]]) -> None:
        err = errors[min(calls["n"], len(errors) - 1)]
        calls["n"] += 1
        raise err

    acc = MagicMock()
    acc.ingest_capsule_events.side_effect = ingest
    return acc


# ---------------------------------------------------------------------------
# in_progress() before each single retry
# ---------------------------------------------------------------------------


def test_in_progress_is_signalled_on_the_whole_batch_before_each_single_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nc, "_IN_PROGRESS_INTERVAL_S", 0.0)
    log: list[str] = []
    consumer = _consumer(_poison_accumulator(log), max_deliver=5)
    runs = ("a", _POISON_RUN, "b")
    msgs = [_msg(delivered=1, run_id=r, log=log) for r in runs]

    _settle(consumer, msgs)

    signal = [f"progress:{r}" for r in runs]
    assert log == [
        "ingest:a,poison,b",  # the group: no signal, the fetch just started the timer
        *signal,
        "ingest:a",
        *signal,
        "ingest:poison",
        *signal,
        "ingest:b",
    ]
    for m in msgs:
        assert m.in_progress.await_count == 3


def test_in_progress_is_throttled_when_the_retries_are_fast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nc, "_IN_PROGRESS_INTERVAL_S", 3600.0)
    consumer = _consumer(_poison_accumulator(), max_deliver=5)
    msgs = [_msg(delivered=1, run_id=r) for r in ("a", _POISON_RUN, "b")]

    _settle(consumer, msgs)

    for m in msgs:
        m.in_progress.assert_not_awaited()
    msgs[0].ack.assert_awaited_once()
    msgs[2].ack.assert_awaited_once()
    msgs[1].nak.assert_awaited_once()


def test_a_failing_in_progress_does_not_abort_the_batch(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(nc, "_IN_PROGRESS_INTERVAL_S", 0.0)
    consumer = _consumer(_poison_accumulator(), max_deliver=3)
    good_a = _msg(delivered=3, run_id="a")
    poison = _msg(delivered=3, run_id=_POISON_RUN)
    good_b = _msg(delivered=3, run_id="b")
    msgs = [good_a, poison, good_b]
    for m in msgs:
        m.in_progress = AsyncMock(side_effect=RuntimeError("nats: connection closed"))

    with caplog.at_level(logging.WARNING, logger=nc.logger.name):
        retry = _settle(consumer, msgs)

    # Same outcome as with working signals: the poison event alone is dead-lettered.
    assert retry is False
    good_a.ack.assert_awaited_once()
    good_b.ack.assert_awaited_once()
    poison.term.assert_awaited_once()
    assert consumer.dead_letter_count == 1
    assert consumer.stats["processed"] == 2
    assert consumer.stats["errors"] == 1
    for m in msgs:
        assert m.in_progress.await_count == 3
    assert "in_progress() failed for 3 of 3 messages" in caplog.text


# ---------------------------------------------------------------------------
# Sink-down short-circuit
# ---------------------------------------------------------------------------


def test_a_down_sink_naks_the_rest_of_the_batch_without_trying_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    acc = _failing_accumulator(ConnectionRefusedError(111, "Connection refused"))
    consumer = _consumer(acc, max_deliver=5)
    msgs = [_msg(delivered=1, run_id=r) for r in ("a", "b", "c", "d", "e")]

    with caplog.at_level(logging.WARNING, logger=nc.logger.name):
        retry = _settle(consumer, msgs)

    assert retry is True
    # One group ingest and _SINK_DOWN_AFTER single retries, not one per message.
    assert acc.ingest_capsule_events.call_count == 1 + nc._SINK_DOWN_AFTER
    for m in msgs:
        m.nak.assert_awaited_once_with(delay=nc._nak_delay(1))
        m.ack.assert_not_awaited()
        m.term.assert_not_awaited()
    assert consumer.dead_letter_count == 0
    assert consumer.stats["errors"] == len(msgs)  # each counted once, tried or not
    assert "3 failed events were not retried" in caplog.text


def test_a_down_sink_still_retries_a_message_on_its_last_delivery() -> None:
    acc = _failing_accumulator(OperationalError("Error executing HTTP request"))
    consumer = _consumer(acc, max_deliver=5)
    first, second, skipped, last = (
        _msg(delivered=1, run_id="a"),
        _msg(delivered=1, run_id="b"),
        _msg(delivered=1, run_id="c"),
        _msg(delivered=5, run_id="d"),
    )

    _settle(consumer, [first, second, skipped, last])

    # Group + the two probes + the message on its last delivery; "c" is not tried.
    assert acc.ingest_capsule_events.call_count == 1 + 2 + 1
    tried = [call.args[0][0]["run_id"] for call in acc.ingest_capsule_events.call_args_list]
    assert tried[1:] == ["a", "b", "d"]
    skipped.nak.assert_awaited_once()
    last.term.assert_awaited_once()
    assert consumer.dead_letter_count == 1
    assert consumer._dead_letter[0]["_error"] == "max_deliver_reached"


def test_different_connection_errors_do_not_short_circuit() -> None:
    acc = _failing_accumulator(
        ConnectionRefusedError("group"),
        ConnectionRefusedError("refused"),
        TimeoutError("timed out"),
    )
    consumer = _consumer(acc, max_deliver=5)
    msgs = [_msg(delivered=1, run_id=r) for r in ("a", "b", "c", "d")]

    _settle(consumer, msgs)

    assert acc.ingest_capsule_events.call_count == 1 + len(msgs)


def test_a_successful_probe_does_not_short_circuit() -> None:
    acc = MagicMock()
    calls = {"n": 0}

    def ingest(events: list[dict[str, Any]]) -> None:
        calls["n"] += 1
        if calls["n"] != 2:  # the group and every retry but the first fail
            raise ConnectionResetError("reset")

    acc.ingest_capsule_events.side_effect = ingest
    consumer = _consumer(acc, max_deliver=5)
    msgs = [_msg(delivered=1, run_id=r) for r in ("a", "b", "c", "d")]

    _settle(consumer, msgs)

    assert acc.ingest_capsule_events.call_count == 1 + len(msgs)
    msgs[0].ack.assert_awaited_once()
    for m in msgs[1:]:
        m.nak.assert_awaited_once()


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (ConnectionRefusedError("refused"), True),
        (TimeoutError("timed out"), True),
        (OSError("network unreachable"), True),
        (OperationalError("Error executing HTTP request"), True),
        (type("IOException", (OperationalError,), {})("disk"), True),
        (RuntimeError("poison row"), False),
        (ValueError("NOT NULL"), False),
        (None, False),
    ],
)
def test_is_connection_error(exc: BaseException | None, expected: bool) -> None:
    assert nc._is_connection_error(exc) is expected


# ---------------------------------------------------------------------------
# Happy path unchanged
# ---------------------------------------------------------------------------


def test_the_happy_path_is_one_ingest_all_acked_and_no_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nc, "_IN_PROGRESS_INTERVAL_S", 0.0)
    acc = MagicMock()
    consumer = _consumer(acc, max_deliver=5)
    msgs = [_msg(delivered=1, run_id=r) for r in ("a", "b", "c")]

    retry = _settle(consumer, msgs)

    assert retry is False
    assert acc.ingest_capsule_events.call_count == 1
    for m in msgs:
        m.ack.assert_awaited_once()
        m.in_progress.assert_not_awaited()
    assert consumer.stats["processed"] == 3
    assert consumer.stats["errors"] == 0
