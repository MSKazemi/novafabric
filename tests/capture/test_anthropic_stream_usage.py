"""A streamed Anthropic reply records the same usage as a non-streamed one.

The stream fold kept ``input_tokens`` and ``output_tokens`` only, so the cache counts of
every ``stream=True`` call (and of ``messages.stream()``) were lost.
"""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.hooks._sdk_streams import AnthropicStreamAccumulator
from novafabric.cost.usage_types import usage_from_anthropic

USAGE = {"input_tokens": 3, "output_tokens": 7,
         "cache_creation_input_tokens": 11, "cache_read_input_tokens": 13}


def ns(value: Any) -> Any:
    if isinstance(value, dict):
        return types.SimpleNamespace(**{k: ns(v) for k, v in value.items()})
    return value


class Usage:
    """A provider ``Usage`` model: attributes and ``model_dump``."""

    def __init__(self, **fields: Any) -> None:
        self._fields = fields
        self.__dict__.update(fields)

    def model_dump(self) -> dict[str, Any]:
        return dict(self._fields)


def _fold(start: Any, delta: Any) -> Any:
    acc = AnthropicStreamAccumulator()
    message = types.SimpleNamespace(id="msg_1", model="claude-x", usage=start)
    acc.add(types.SimpleNamespace(type="message_start", message=message))
    acc.add(types.SimpleNamespace(
        type="message_delta", delta=ns({"stop_reason": "end_turn"}), usage=delta))
    return acc.response().usage


@pytest.mark.parametrize("shape", [dict, Usage, types.SimpleNamespace], ids=str)
def test_streamed_usage_equals_the_non_streamed_usage(shape: Any) -> None:
    usage = _fold(shape(**{**USAGE, "output_tokens": 1}), shape(output_tokens=7))
    assert usage_from_anthropic(usage) == usage_from_anthropic(USAGE)
    assert (usage.input_tokens, usage.output_tokens) == (3, 7)


def test_the_final_event_wins_and_a_null_there_erases_nothing() -> None:
    usage = _fold(
        Usage(**USAGE),
        Usage(output_tokens=9, input_tokens=5, cache_read_input_tokens=None,
              cache_creation_input_tokens=None),
    )
    assert usage_from_anthropic(usage) == {
        "input_tokens": 5, "output_tokens": 9, "cached_tokens": 13, "cache_write_tokens": 11}


def test_a_count_the_stream_never_sent_is_absent() -> None:
    usage = _fold(Usage(input_tokens=3), Usage(output_tokens=7))
    assert usage_from_anthropic(usage) == {"input_tokens": 3, "output_tokens": 7}
    assert usage_from_anthropic(_fold(None, None)) is None


@pytest.mark.parametrize("helper", [False, True], ids=["create-stream", "stream-helper"])
def test_the_streamed_record_holds_the_cache_counts(tmp_path: Path, helper: bool) -> None:
    from novafabric.capture.capsule import CapsuleWriter
    from novafabric.capture.hooks._anthropic import AnthropicHook

    writer = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    writer.open()
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    done = hook._on_stream_done(
        "2026-01-01T00:00:00Z", 0.0, {"model": "claude-x", "messages": []}, None,
        "messages.stream" if helper else None)
    acc = AnthropicStreamAccumulator()
    acc.add(ns({"type": "message_start", "message": {
        "id": "msg_1", "model": "claude-x", "usage": {**USAGE, "output_tokens": 1}}}))
    acc.add(ns({"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 7}}))
    done(acc.response(), 2, 1, True)
    record = json.loads((writer.capsule_dir / "model-calls.jsonl").read_text())
    assert record["nova.usage"] == usage_from_anthropic(USAGE)
