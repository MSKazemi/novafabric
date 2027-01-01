"""An interrupted ``record.tool`` call that was retried does not block a mocked replay.

The interrupted call has no answer to serve. Matched first, it would stand before
the retry's record, and a strict replay of a run with a timeout and a retry would
be refused.
"""

from __future__ import annotations

from typing import Any

from novafabric.capture import _tool_codec
from novafabric.capture.hooks._python_tool import INTERRUPTED_REASON
from novafabric.replay._contract import without_retried_interruptions


def _call(cid: str, *, key: str = "a", interrupted: bool = False) -> dict[str, Any]:
    extensions: dict[str, Any] = {
        "io.novafabric.tool_surface": "python.function",
        _tool_codec.RESULT_CODEC_EXT: _tool_codec.CODEC_JSON,
    }
    record: dict[str, Any] = {
        "tool_call_id": cid, "tool_name": "fetch", "transport": "python",
        "arguments": {"key": key}, "result": {"value": {"k": key}}, "status": "success",
        "extensions": extensions,
    }
    if interrupted:
        record.update(result=None, status="error", error={"type": "CancelledError"})
        extensions[_tool_codec.RESULT_CODEC_EXT] = _tool_codec.CODEC_NOT_SERVABLE
        extensions[_tool_codec.NOT_SERVABLE_REASON_EXT] = INTERRUPTED_REASON
    return record


def _ids(records: list[dict[str, Any]]) -> list[str]:
    return [r["tool_call_id"] for r in without_retried_interruptions(records)]


def test_an_interrupted_call_that_was_retried_is_left_out() -> None:
    records = [_call("t1", interrupted=True), _call("t2", interrupted=True), _call("t3")]
    assert _ids(records) == ["t3"]


def test_the_calls_around_it_stay_in_order() -> None:
    records = [_call("first"), _call("cut", interrupted=True), _call("retry")]
    assert _ids(records) == ["first", "retry"]


def test_an_interrupted_call_that_was_not_made_again_stays() -> None:
    records = [_call("done"), _call("cut", interrupted=True)]
    assert _ids(records) == ["done", "cut"]
    other = [_call("cut", interrupted=True), _call("other", key="b")]
    assert _ids(other) == ["cut", "other"]


def test_a_retry_that_cannot_be_served_does_not_stand_in() -> None:
    retry = _call("retry", interrupted=True)
    assert _ids([_call("cut", interrupted=True), retry]) == ["cut", "retry"]
