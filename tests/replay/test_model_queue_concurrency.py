"""Parallel model calls take one recorded reply each.

A workload that asks the same question from several threads (sampling, voting,
a ``ThreadPoolExecutor``) reaches the reply queue concurrently. Reading the queue
position and advancing it must be one step, or two threads are served the same
reply, one recorded reply is never served and no divergence says so.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from novafabric.replay._contract import ReplayEventLog
from novafabric.replay._dispatcher import MockModelDispatcher

_REQUEST = {"model": "m", "messages": [{"role": "user", "content": "q"}]}


class _SlowEventLog(ReplayEventLog):
    """Every event write gives the other threads time to run, as a real write can."""

    def emit(self, event: str, **fields: Any) -> None:
        time.sleep(0.02)
        super().emit(event, **fields)


def _record(call_id: str) -> dict[str, Any]:
    return {
        "model_call_id": call_id,
        "gen_ai.system": "openai",
        "gen_ai.request.model": _REQUEST["model"],
        "gen_ai.request.messages": _REQUEST["messages"],
        # Without a recorded choice a call is not replayable and takes no place in the queue.
        "gen_ai.response.choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": call_id},
                "finish_reason": "stop",
            }
        ],
    }


def test_parallel_threads_are_each_served_their_own_reply(tmp_path: Path) -> None:
    ids = ["m-1", "m-2", "m-3", "m-4"]
    dispatcher = MockModelDispatcher(
        [_record(i) for i in ids],
        divergence_policy="fail",
        events=_SlowEventLog(tmp_path / "events.jsonl"),
    )
    start = threading.Barrier(len(ids))
    served: list[str] = []

    def call() -> None:
        start.wait(timeout=10)
        record, error = dispatcher._take("openai", request=dict(_REQUEST))
        assert error is None
        served.append(record["model_call_id"])

    threads = [threading.Thread(target=call) for _ in ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(served) == ids
    assert dispatcher._index["openai"] == len(ids)
