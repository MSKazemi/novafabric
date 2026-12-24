"""Some gateways stream Chat Completions tool calls without an ``index``. Parallel calls are
recorded as separate calls then, and a mocked replay serves them as such."""
from __future__ import annotations

from typing import Any

import pytest

from novafabric.capture.hooks._sdk_streams import (
    OpenAIChatStreamAccumulator,
    attach_stream_fragments,
)
from novafabric.capture.hooks._stream_fragments import chat_chunk_kind
from novafabric.capture.hooks._tool_call_refs import openai_tool_call_refs_with_dropped
from novafabric.replay._dispatcher import _openai_chat_chunks
from novafabric.replay._stream_bytes import BYTES_OTHER_CHUNKS, StreamPlan

chat = pytest.importorskip("openai.types.chat")
models = pytest.importorskip("openai._models")

TWO_CALLS = [("1", "f", '{"a":1}'), ("2", "g", '{"b":2}')]


def _delta(arguments: str, **more: Any) -> dict[str, Any]:
    name = more.pop("name", None)
    return {"function": {"arguments": arguments, **({"name": name} if name else {})}, **more}


def _chunks(*calls: dict[str, Any]) -> list[Any]:
    """One chunk per delta, built as the SDK builds what it receives: nothing validated."""
    deltas: list[dict[str, Any]] = [{"role": "assistant", "content": None}]
    deltas += [{"tool_calls": [call]} for call in calls]
    choices: list[dict[str, Any]] = [
        {"index": 0, "delta": delta, "finish_reason": None} for delta in deltas
    ]
    choices.append({"index": 0, "delta": {}, "finish_reason": "tool_calls"})
    return [
        models.construct_type(type_=chat.ChatCompletionChunk, value={
            "id": "c", "object": "chat.completion.chunk", "created": 0, "model": "m",
            "choices": [choice],
        })
        for choice in choices
    ]


def _fold(chunks: list[Any]) -> OpenAIChatStreamAccumulator:
    accumulator = OpenAIChatStreamAccumulator()
    for chunk in chunks:
        accumulator.add(chunk)
    return accumulator


def _calls(accumulator: OpenAIChatStreamAccumulator) -> list[tuple[str, str, str]]:
    [choice] = accumulator.response().choices
    return [(c.id, c.function.name, c.function.arguments) for c in choice.message.tool_calls]


def _parallel(**index: Any) -> list[Any]:
    return _chunks(
        _delta('{"a"', id="1", name="f", **index), _delta(":1}", **index),
        _delta('{"b"', id="2", name="g", **index), _delta(":2}", **index),
    )


@pytest.mark.parametrize("index", [{}, {"index": None}], ids=["absent", "null"])
def test_parallel_calls_without_an_index_are_recorded_apart(index: dict[str, Any]) -> None:
    assert _calls(_fold(_parallel(**index))) == TWO_CALLS


def test_a_repeated_id_continues_its_call() -> None:
    chunks = _chunks(_delta('{"a"', id="1", name="f"), _delta(":1}", id="1"))
    assert _calls(_fold(chunks)) == TWO_CALLS[:1]


def test_an_index_still_decides_when_there_is_one() -> None:
    chunks = _chunks(
        _delta('{"a"', id="1", name="f", index=0), _delta('{"b"', id="2", name="g", index=1),
        _delta(":1}", index=0), _delta(":2}", index=1),
    )
    assert _calls(_fold(chunks)) == TWO_CALLS


def test_a_mocked_replay_serves_the_calls_apart_and_cut_as_recorded() -> None:
    accumulator = _fold(_parallel())
    [choice] = accumulator.response().choices
    refs, dropped = openai_tool_call_refs_with_dropped(choice.message)
    assert dropped == 0
    record: dict[str, Any] = {
        "gen_ai.response.id": "c", "gen_ai.response.model": "m",
        "nova.streaming": {"streamed": True, "chunk_count": 6},
        "gen_ai.response.choices": [{
            "index": 0, "finish_reason": "tool_calls",
            "message": {"role": "assistant", "content": None, "tool_calls": refs},
        }],
    }
    attach_stream_fragments(record, accumulator)
    plan = StreamPlan(record)

    served = _openai_chat_chunks(record, include_usage=False, plan=plan)

    assert _calls(_fold(served)) == TWO_CALLS
    deltas = [c for chunk in served for c in chunk.choices[0].delta.tool_calls or []]
    assert [(d.index, d.function.arguments) for d in deltas] == [
        (0, '{"a"'), (0, ":1}"), (1, '{"b"'), (1, ":2}"),
    ]
    # Replay sends an index, which the gateway did not, and the check says so.
    plan.served_chunks(chat_chunk_kind, served)
    assert plan.outcome() == BYTES_OTHER_CHUNKS
