"""NATS consumer: a fetched event that fails ingest on every delivery is not redelivered forever.

Failed ingests of fetched events are nak-ed and not dead-lettered (they will be
retried), but the JetStream consumer had no ``max_deliver``: an event that passed the
field checks and still failed ingest every time was redelivered forever and only
counted in ``errors``. Now the consumer is created with a bounded ``max_deliver``
(default 10, ``NOVA_NATS_MAX_DELIVER`` or the ``max_deliver`` argument overrides it),
and the failed delivery that reaches the bound is dead-lettered and ``term()``-ed.
Earlier deliveries are nak-ed with a growing delay. The bound is applied client-side
too, so it also holds for a durable consumer an older version created without one.

start() used to push-subscribe first, which created the durable as a push consumer
that the pull fetch could never read from; it now makes one pull subscribe.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip("nats")

from nats.js.api import AckPolicy, DeliverPolicy  # noqa: E402

from novafabric.evidence_fabric import nats_consumer as nc  # noqa: E402

_EVENT: dict[str, Any] = {"event_type": "model_call", "run_id": "r1"}


@pytest.fixture(autouse=True)
def _no_env_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVA_NATS_MAX_DELIVER", raising=False)


def _failing_accumulator() -> MagicMock:
    acc = MagicMock()
    acc.ingest_capsule_events.side_effect = RuntimeError("poison row")
    acc.ingest_edges.side_effect = RuntimeError("poison row")
    return acc


def _consumer(accumulator: Any, **kwargs: Any) -> nc.NATSJetStreamConsumer:
    return nc.NATSJetStreamConsumer(
        accumulator=accumulator, batch_size=10, fetch_timeout=0.01, **kwargs
    )


def _msg(delivered: int | None, payload: dict[str, Any] | None = None) -> MagicMock:
    msg = MagicMock()
    msg.data = json.dumps(payload if payload is not None else _EVENT).encode()
    msg.metadata = SimpleNamespace(num_delivered=delivered)
    msg.ack = AsyncMock(return_value=None)
    msg.nak = AsyncMock(return_value=None)
    msg.term = AsyncMock(return_value=None)
    return msg


def _settle(consumer: nc.NATSJetStreamConsumer, msgs: list[MagicMock]) -> bool:
    async def scenario() -> bool:
        settled = await consumer._process_raw([m.data for m in msgs], redeliverable=True)
        return await consumer._settle_fetched(msgs, settled)

    return asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Settling a failed delivery
# ---------------------------------------------------------------------------


def test_a_failure_below_the_bound_is_nak_ed_and_not_dead_lettered() -> None:
    consumer = _consumer(_failing_accumulator(), max_deliver=3)
    msg = _msg(delivered=2)

    retry = _settle(consumer, [msg])

    assert retry is True
    msg.nak.assert_awaited_once_with(delay=nc._nak_delay(2))
    msg.term.assert_not_awaited()
    msg.ack.assert_not_awaited()
    assert consumer.dead_letter_count == 0
    assert consumer.stats["errors"] == 1


def test_a_failure_at_the_bound_is_dead_lettered_and_terminated() -> None:
    consumer = _consumer(_failing_accumulator(), max_deliver=3)
    msg = _msg(delivered=3)

    retry = _settle(consumer, [msg])

    assert retry is False
    msg.term.assert_awaited_once()
    msg.nak.assert_not_awaited()
    msg.ack.assert_not_awaited()
    assert consumer.dead_letter_count == 1
    record = consumer._dead_letter[0]
    assert record["_error"] == "max_deliver_reached"
    assert record["_deliveries"] == 3
    assert json.loads(record["_raw"]) == _EVENT


def test_a_failure_past_the_bound_from_an_unbounded_old_consumer_is_terminated() -> None:
    # A durable consumer an older version created has no server bound and keeps
    # redelivering; the client-side bound still settles it.
    consumer = _consumer(_failing_accumulator(), max_deliver=3)
    msg = _msg(delivered=40)

    _settle(consumer, [msg])

    msg.term.assert_awaited_once()
    assert consumer.dead_letter_count == 1


def test_an_unreadable_delivery_count_is_nak_ed_never_dead_lettered_on_a_guess() -> None:
    consumer = _consumer(_failing_accumulator(), max_deliver=1)
    msg = _msg(delivered=None)

    retry = _settle(consumer, [msg])

    assert retry is True
    msg.nak.assert_awaited_once_with(delay=nc._REDELIVERY_BACKOFF_S)
    msg.term.assert_not_awaited()
    assert consumer.dead_letter_count == 0


class _NotJetStream:
    """A message whose reply subject carries no JetStream metadata."""

    @property
    def metadata(self) -> Any:
        raise ValueError("no reply subject")


def test_the_delivery_count_is_none_when_it_cannot_be_read() -> None:
    assert nc._delivery_count(_NotJetStream()) is None
    assert nc._delivery_count(SimpleNamespace(metadata=SimpleNamespace(num_delivered="3"))) is None
    assert nc._delivery_count(SimpleNamespace(metadata=SimpleNamespace(num_delivered=3))) == 3


def test_a_successful_delivery_at_the_bound_is_acked() -> None:
    consumer = _consumer(MagicMock(), max_deliver=3)
    msg = _msg(delivered=3)

    retry = _settle(consumer, [msg])

    assert retry is False
    msg.ack.assert_awaited_once()
    msg.term.assert_not_awaited()
    assert consumer.dead_letter_count == 0


def test_only_the_exhausted_message_of_a_failed_group_is_dead_lettered() -> None:
    consumer = _consumer(_failing_accumulator(), max_deliver=3)
    fresh = _msg(delivered=1)
    exhausted = _msg(delivered=3, payload={**_EVENT, "run_id": "r2"})

    _settle(consumer, [fresh, exhausted])

    fresh.nak.assert_awaited_once()
    fresh.term.assert_not_awaited()
    exhausted.term.assert_awaited_once()
    assert consumer.dead_letter_count == 1
    assert json.loads(consumer._dead_letter[0]["_raw"])["run_id"] == "r2"


def test_a_failed_term_still_leaves_the_dead_letter_record() -> None:
    consumer = _consumer(_failing_accumulator(), max_deliver=2)
    msg = _msg(delivered=2)
    msg.term = AsyncMock(side_effect=RuntimeError("connection lost"))

    _settle(consumer, [msg])

    assert consumer.dead_letter_count == 1


def test_the_drain_loop_terminates_a_message_at_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nc, "_REDELIVERY_BACKOFF_S", 0.0)
    consumer = _consumer(_failing_accumulator(), max_deliver=2)
    msg = _msg(delivered=2)
    calls = {"n": 0}

    async def fake_fetch(batch: int, timeout: float) -> list[Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            return [msg]
        raise RuntimeError("timeout")

    consumer._sub = MagicMock(fetch=fake_fetch)
    consumer._running = True

    async def scenario() -> None:
        task = asyncio.create_task(consumer._drain_loop())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10.0
        while not msg.term.await_count and loop.time() < deadline:
            await asyncio.sleep(0.01)
        consumer._running = False
        await asyncio.wait_for(task, timeout=10.0)

    asyncio.run(scenario())

    msg.term.assert_awaited_once()
    msg.nak.assert_not_awaited()
    assert consumer.dead_letter_count == 1


def test_the_nak_delay_grows_and_is_capped() -> None:
    assert nc._nak_delay(None) == nc._REDELIVERY_BACKOFF_S
    assert nc._nak_delay(1) == nc._REDELIVERY_BACKOFF_S
    assert nc._nak_delay(2) == 2 * nc._REDELIVERY_BACKOFF_S
    assert nc._nak_delay(3) > nc._nak_delay(2)
    assert nc._nak_delay(10_000) == nc._MAX_NAK_DELAY_S


# ---------------------------------------------------------------------------
# The bound: default, overrides, invalid values
# ---------------------------------------------------------------------------


def test_the_default_bound() -> None:
    assert _consumer(MagicMock())._max_deliver == nc._DEFAULT_MAX_DELIVER == 10


def test_the_environment_overrides_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_NATS_MAX_DELIVER", "7")
    assert _consumer(MagicMock())._max_deliver == 7


def test_the_argument_overrides_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_NATS_MAX_DELIVER", "7")
    assert _consumer(MagicMock(), max_deliver=4)._max_deliver == 4


def test_an_empty_environment_value_means_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_NATS_MAX_DELIVER", "  ")
    assert _consumer(MagicMock())._max_deliver == nc._DEFAULT_MAX_DELIVER


@pytest.mark.parametrize("raw", ["abc", "0", "-3", "2.5"])
def test_an_unusable_environment_value_is_refused(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("NOVA_NATS_MAX_DELIVER", raw)
    with pytest.raises(ValueError, match="NOVA_NATS_MAX_DELIVER"):
        _consumer(MagicMock())


@pytest.mark.parametrize("value", [0, -1, True])
def test_an_unusable_argument_is_refused(value: Any) -> None:
    with pytest.raises(ValueError, match="max_deliver"):
        _consumer(MagicMock(), max_deliver=value)


# ---------------------------------------------------------------------------
# start(): the consumer config and an existing consumer
# ---------------------------------------------------------------------------


def _start(
    consumer: nc.NATSJetStreamConsumer, consumer_info: Any = None
) -> MagicMock:
    sub = MagicMock()
    sub.fetch = AsyncMock(return_value=[])
    if consumer_info is not None:
        sub.consumer_info = consumer_info
    js = MagicMock()
    js.subscribe = AsyncMock()
    js.pull_subscribe = AsyncMock(return_value=sub)
    conn = MagicMock()
    conn.jetstream = MagicMock(return_value=js)
    conn.drain = AsyncMock(return_value=None)
    conn.close = AsyncMock(return_value=None)
    fake_nats = MagicMock()
    fake_nats.connect = AsyncMock(return_value=conn)

    async def scenario() -> None:
        await consumer.start()
        await consumer.stop()

    with patch.object(nc, "nats", fake_nats):
        asyncio.run(scenario())
    return js


def _info(max_deliver: int | None, deliver_subject: str | None = None) -> AsyncMock:
    return AsyncMock(
        return_value=SimpleNamespace(
            config=SimpleNamespace(max_deliver=max_deliver, deliver_subject=deliver_subject)
        )
    )


def test_the_consumer_config_carries_the_bound() -> None:
    js = _start(_consumer(MagicMock()))

    config = js.pull_subscribe.await_args.kwargs["config"]
    assert config.max_deliver == nc._DEFAULT_MAX_DELIVER
    assert config.ack_policy == AckPolicy.EXPLICIT
    assert config.deliver_policy == DeliverPolicy.NEW
    js.subscribe.assert_not_awaited()


def test_the_consumer_config_carries_the_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_NATS_MAX_DELIVER", "4")
    js = _start(_consumer(MagicMock()))

    assert js.pull_subscribe.await_args.kwargs["config"].max_deliver == 4


def test_a_smaller_bound_on_an_existing_consumer_is_the_one_settled_at() -> None:
    consumer = _consumer(MagicMock(), max_deliver=10)
    _start(consumer, consumer_info=_info(max_deliver=3))

    assert consumer._effective_max_deliver == 3


@pytest.mark.parametrize("server_bound", [-1, 0, None, 50])
def test_an_unbounded_or_larger_server_bound_keeps_the_client_bound(
    server_bound: int | None,
) -> None:
    consumer = _consumer(MagicMock(), max_deliver=10)
    _start(consumer, consumer_info=_info(max_deliver=server_bound))

    assert consumer._effective_max_deliver == 10


def test_an_unreadable_consumer_info_does_not_fail_start() -> None:
    consumer = _consumer(MagicMock(), max_deliver=6)
    _start(consumer, consumer_info=AsyncMock(side_effect=RuntimeError("timeout")))

    assert consumer._effective_max_deliver == 6


def test_a_push_consumer_left_by_an_older_version_is_reported(
    caplog: pytest.LogCaptureFixture,
) -> None:
    consumer = _consumer(MagicMock())
    with caplog.at_level(logging.WARNING, logger=nc.__name__):
        _start(consumer, consumer_info=_info(max_deliver=-1, deliver_subject="_INBOX.x"))

    assert any("push-based" in r.getMessage() for r in caplog.records)
