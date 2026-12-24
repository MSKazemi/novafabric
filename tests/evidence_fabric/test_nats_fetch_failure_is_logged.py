"""A pull loop whose every fetch fails says so; an idle subject stays quiet."""

from __future__ import annotations

import asyncio
import logging

import pytest

from novafabric.evidence_fabric.nats_consumer import NATSJetStreamConsumer


@pytest.mark.parametrize(
    "failure, warnings",
    [(RuntimeError("nats: connection closed"), 1), (TimeoutError(), 0)],
    ids=["closed-connection", "idle"],
)
def test_fetch_failure_is_warned_once(caplog, failure: Exception, warnings: int) -> None:
    pytest.importorskip("nats")
    fetches = 0

    class _Sub:
        async def fetch(self, batch: int, timeout: float) -> list:
            nonlocal fetches
            fetches += 1
            raise failure

    async def _run() -> None:
        consumer = NATSJetStreamConsumer(accumulator=object())
        consumer._sub, consumer._running = _Sub(), True
        task = asyncio.create_task(consumer._drain_loop())
        while fetches < 3:
            await asyncio.sleep(0.01)
        consumer._running = False
        await task

    with caplog.at_level(logging.WARNING, logger="novafabric.evidence_fabric.nats_consumer"):
        asyncio.run(_run())

    assert len([r for r in caplog.records if "pull failed" in r.getMessage()]) == warnings
