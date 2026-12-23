"""A NATS message is acknowledged only once its edges are written to KuzuDB.

It used to be acked before the flush, so a failed or interrupted flush lost the edges with
nothing left to redeliver.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from novafabric.lineage.consumer import LineageConsumer

from .test_lineage_consumer_nats import (
    _build_fake_kuzu,
    _build_fake_nats,
    _make_event,
    _StopLoop,
)


class _Run:
    """One ``run_from_nats`` over fixed fetch batches, recording acks and flushes in order."""

    def __init__(
        self,
        batches: list[list[dict[str, Any]]],
        *,
        fail_flushes: int = 0,
        max_ack_pending: int | None = None,
    ) -> None:
        self.log: list[str] = []
        self.batches = batches
        self.fail_flushes = fail_flushes
        self.max_ack_pending = max_ack_pending
        self.consumer = LineageConsumer(nats_url="nats://mocked:4222")
        self.js = MagicMock()

    def _msg(self, event: dict[str, Any]) -> MagicMock:
        msg = MagicMock()
        msg.data = json.dumps(event).encode()
        msg.ack = AsyncMock(side_effect=lambda: self.log.append(f"ack:{event['event_id']}"))
        return msg

    def _flush(self, edges: list[dict[str, Any]], conn: Any) -> int:
        ids = ",".join(e["source_event_id"] for e in edges)
        if self.fail_flushes:
            self.fail_flushes -= 1
            self.log.append(f"failed:{ids}")
            raise RuntimeError("kuzu COPY failed")
        self.log.append(f"flush:{ids}")
        return len(edges)

    def go(self, **kwargs: Any) -> list[str]:
        pending = list(self.batches)

        async def fetch(**_: Any) -> list[MagicMock]:
            if not pending:
                raise _StopLoop("done")
            self.log.append("fetch")
            return [self._msg(e) for e in pending.pop(0)]

        sub = MagicMock()
        sub.fetch = fetch
        if self.max_ack_pending is not None:
            info = MagicMock()
            info.config.max_ack_pending = self.max_ack_pending
            sub.consumer_info = AsyncMock(return_value=info)
        self.js.find_stream_name_by_subject = AsyncMock(return_value="novafabric-lineage")
        self.js.pull_subscribe = AsyncMock(return_value=sub)
        nats_mod, errors_mod = _build_fake_nats(self.js)
        api_mod = types.ModuleType("nats.js.api")
        api_mod.ConsumerConfig = lambda **kw: types.SimpleNamespace(**kw)
        kuzu_mod, _ = _build_fake_kuzu()
        modules = {
            "nats": nats_mod,
            "nats.errors": errors_mod,
            "nats.js": types.ModuleType("nats.js"),
            "nats.js.api": api_mod,
            "kuzu": kuzu_mod,
        }
        with patch.object(self.consumer, "bulk_insert_edges", side_effect=self._flush):
            with patch.dict(sys.modules, modules):
                with pytest.raises(_StopLoop):
                    asyncio.run(self.consumer.run_from_nats(**kwargs))
        return self.log


def test_a_message_is_acked_after_the_flush_that_holds_its_edges() -> None:
    log = _Run([[_make_event(0)], [_make_event(1)]]).go(flush_batch_size=2, flush_interval_s=999)

    assert log == ["fetch", "fetch", "flush:n0,n1", "ack:n0", "ack:n1"]


def test_an_unflushed_message_is_not_acked_when_the_loop_stops() -> None:
    log = _Run([[_make_event(0)]]).go(flush_batch_size=99, flush_interval_s=999)

    assert log == ["fetch"]


def test_an_event_with_no_edge_is_acked_at_once() -> None:
    plain = {"event_id": "n9", "event_type": "Heartbeat"}

    log = _Run([[plain]]).go(flush_batch_size=99, flush_interval_s=999)

    assert log == ["fetch", "ack:n9"]


def test_a_failed_flush_acks_nothing_and_the_redelivery_is_processed_again() -> None:
    # Two failures: the flush, and the message written alone after it.
    run = _Run([[_make_event(0)], [_make_event(0)]], fail_flushes=2)

    log = run.go(flush_batch_size=1, flush_interval_s=999)

    assert log == ["fetch", "failed:n0", "failed:n0", "fetch", "flush:n0", "ack:n0"]


def test_a_redelivery_before_the_flush_is_not_acked_early() -> None:
    run = _Run([[_make_event(0)], [_make_event(0)], [_make_event(1)]])

    log = run.go(flush_batch_size=2, flush_interval_s=999)

    assert log == ["fetch", "fetch", "fetch", "flush:n0,n1", "ack:n0", "ack:n0", "ack:n1"]


def test_it_flushes_when_the_server_will_deliver_no_more_unacked_messages() -> None:
    """Holding acks must not stall a consumer at its ``max_ack_pending``."""
    run = _Run([[_make_event(0), _make_event(1)]], max_ack_pending=2)

    log = run.go(flush_batch_size=99, flush_interval_s=999)

    assert log == ["fetch", "flush:n0,n1", "ack:n0", "ack:n1"]


def test_a_new_consumer_may_hold_a_whole_flush_batch() -> None:
    run = _Run([])

    run.go(flush_batch_size=2000, flush_interval_s=30)

    config = run.js.pull_subscribe.call_args.kwargs["config"]
    assert config.max_ack_pending >= 2000
    assert config.ack_wait >= 60
