"""A streamed reply is folded only up to the cap; the workload still gets every chunk.

The record keeps the start of the reply (so it keeps its replay position), says it is
cut, and a mocked replay says so when it serves it.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from novafabric.capture.hooks import _sdk_streams
from novafabric.capture.hooks._ollama import OllamaAccumulator, apply_response
from novafabric.capture.hooks._sdk_streams import (
    RESPONSE_TRUNCATED_EXT,
    AnthropicStreamAccumulator,
    OpenAIChatStreamAccumulator,
    OpenAIResponsesStreamAccumulator,
    RecordingStream,
    attach_stream_fragments,
)
from novafabric.replay._dispatcher import MockModelDispatcher

CAP = 10


@pytest.fixture(autouse=True)
def small_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_sdk_streams, "MAX_FOLDED_CHARS", CAP)
    # The tests below are about where the cap falls; the withheld end has its own.
    monkeypatch.setattr(_sdk_streams, "CUT_TAIL_CHARS", 0)


def chat_chunk(**delta: Any) -> dict[str, Any]:
    return {"id": "c", "model": "m", "choices": [{"index": 0, "delta": delta}]}


def finish_chunk(reason: str = "stop") -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}


def tool_chunk(index: int, name: str, arguments: str) -> dict[str, Any]:
    return chat_chunk(tool_calls=[
        {"index": index, "id": f"t{index}", "function": {"name": name, "arguments": arguments}},
    ])


def test_every_chunk_reaches_the_workload() -> None:
    chunks = [chat_chunk(content="abcdef") for _ in range(5)] + [finish_chunk()]
    done: list[Any] = []
    stream = RecordingStream(
        iter(chunks), OpenAIChatStreamAccumulator(), lambda *args: done.append(args)
    )

    assert list(stream) == chunks
    (response, count, _, complete, error) = done[0]
    assert (count, complete, error) == (len(chunks), True, None)
    assert response.choices[0].message.content == "abcdefabcd"
    assert response.choices[0].finish_reason == "stop"


def test_a_cut_chat_reply_is_marked() -> None:
    acc = OpenAIChatStreamAccumulator()
    for chunk in (chat_chunk(content="abcdef"), chat_chunk(content="ghijkl"), finish_chunk()):
        acc.add(chunk)
    record: dict[str, Any] = {}
    attach_stream_fragments(record, acc)

    assert str(CAP) in record["extensions"][RESPONSE_TRUNCATED_EXT]
    assert record["extensions"]["io.novafabric.stream_fragments"]["truncated"] is True


def test_a_reply_within_the_cap_is_not_marked() -> None:
    acc = OpenAIChatStreamAccumulator()
    acc.add(chat_chunk(content="abcdefghij"))
    record: dict[str, Any] = {}
    attach_stream_fragments(record, acc)

    assert RESPONSE_TRUNCATED_EXT not in record["extensions"]


def test_a_tool_call_cut_to_nothing_is_not_a_call_without_arguments() -> None:
    acc = OpenAIChatStreamAccumulator()
    acc.add(tool_chunk(0, "first", '{"a": "bc"}'))
    acc.add(tool_chunk(1, "second", '{"path": "/"}'))
    first, second = acc.response().choices[0].message.tool_calls

    assert first.function.arguments == {"_unparsed": '{"a": "bc"'}
    assert second.function.arguments == {"_unparsed": ""}


def test_a_legacy_function_call_cut_to_nothing_is_marked() -> None:
    acc = OpenAIChatStreamAccumulator()
    acc.add(chat_chunk(content="abcdefghij"))
    acc.add(chat_chunk(function_call={"name": "drop", "arguments": '{"all": true}'}))

    call = acc.response().choices[0].message.function_call

    assert call.arguments == {"_unparsed": ""}


def test_a_cut_anthropic_reply_keeps_its_start_and_its_stop_reason() -> None:
    acc = AnthropicStreamAccumulator()
    for event in (
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "text_delta", "text": "abcdefghijkl"}},
        {"type": "content_block_start", "index": 1,
         "content_block": {"type": "tool_use", "id": "t", "name": "n", "input": {}}},
        {"type": "content_block_delta", "index": 1,
         "delta": {"type": "input_json_delta", "partial_json": '{"a": 1}'}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
    ):
        acc.add(event)
    text, call = acc.response().content

    assert text.text == "abcdefghij"
    assert call.input == {"_unparsed": ""}
    assert acc.response().stop_reason == "tool_use"
    assert acc.truncated


def test_a_responses_stream_without_its_final_event_is_marked() -> None:
    acc = OpenAIResponsesStreamAccumulator()
    acc.add({"type": "response.output_text.delta", "output_index": 0, "delta": "abcdefghijkl"})

    assert acc.truncated
    assert acc.response().output[0].content[0].text == "abcdefghij"


def test_the_final_responses_object_is_recorded_whole() -> None:
    acc = OpenAIResponsesStreamAccumulator()
    acc.add({"type": "response.output_text.delta", "output_index": 0, "delta": "abcdefghijkl"})
    final = {"id": "r", "status": "completed", "output": []}
    acc.add({"type": "response.completed", "response": final})

    assert acc.truncated is None
    assert acc.response() is final


def test_a_caller_that_holds_the_body_is_not_capped() -> None:
    acc = OpenAIResponsesStreamAccumulator(bounded=False)
    acc.add({"type": "response.output_text.delta", "output_index": 0, "delta": "abcdefghijkl"})

    assert acc.truncated is None
    assert acc.response().output[0].content[0].text == "abcdefghijkl"


def test_a_cut_ollama_reply_is_marked_and_keeps_its_done_fields() -> None:
    acc = OllamaAccumulator("ollama.chat")
    acc.add({"model": "m", "message": {"role": "assistant", "content": "abcdef"}, "done": False})
    acc.add({"model": "m", "message": {"role": "assistant", "content": "ghijkl"}, "done": False})
    acc.add({"model": "m", "message": {"role": "assistant", "content": ""}, "done": True,
             "done_reason": "stop", "eval_count": 3})
    record: dict[str, Any] = {"gen_ai.request.model": "m"}
    apply_response(record, acc, streamed=True, chunk_count=3, first_ms=1)

    (choice,) = record["gen_ai.response.choices"]
    assert choice["message"]["content"] == "abcdefghij"
    assert choice["finish_reason"] == "stop"
    assert record["gen_ai.usage.output_tokens"] == 3
    assert RESPONSE_TRUNCATED_EXT in record["extensions"]
    assert "io.novafabric.ollama.chunks" not in record["extensions"]
    assert "io.novafabric.stream_body" not in record["extensions"]


def test_a_secret_cut_by_the_cap_leaves_no_start(monkeypatch: pytest.MonkeyPatch) -> None:
    head = "see the log. "
    url = "postgres://app:" + "pw" * 12  # the cap falls before the "@host"
    monkeypatch.setattr(_sdk_streams, "MAX_FOLDED_CHARS", len(head) + len(url))
    monkeypatch.setattr(_sdk_streams, "CUT_TAIL_CHARS", len(url))
    acc = OpenAIChatStreamAccumulator()
    for piece in (head, url, "@db.internal/prod"):
        acc.add(chat_chunk(content=piece))

    assert acc.response().choices[0].message.content == head


def test_a_cut_field_is_redacted_before_its_end_is_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = "sk-" + "a1B2c3D4" * 6
    text = f"key {key} then more"
    monkeypatch.setattr(_sdk_streams, "MAX_FOLDED_CHARS", len(text))
    # Without redaction first, this cut would fall inside the key.
    monkeypatch.setattr(_sdk_streams, "CUT_TAIL_CHARS", 20)
    acc = OpenAIChatStreamAccumulator()
    acc.add(chat_chunk(content=text))
    acc.add(chat_chunk(content="!"))

    assert "a1B2" not in acc.response().choices[0].message.content


def test_a_field_that_ended_before_the_cap_keeps_its_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_sdk_streams, "CUT_TAIL_CHARS", 100)
    acc = AnthropicStreamAccumulator()
    for event in (
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "text_delta", "text": "abcdef"}},
        {"type": "content_block_start", "index": 1,
         "content_block": {"type": "tool_use", "id": "t", "name": "n", "input": {}}},
        {"type": "content_block_delta", "index": 1,
         "delta": {"type": "input_json_delta", "partial_json": '{"a": 12345}'}},
    ):
        acc.add(event)
    text, call = acc.response().content

    assert text.text == "abcdef"
    assert call.input == {"_unparsed": ""}


def test_a_cut_ollama_reply_withholds_its_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_sdk_streams, "CUT_TAIL_CHARS", 4)
    acc = OllamaAccumulator("ollama.generate")
    acc.add({"model": "m", "response": "abcdefghijkl", "done": False})
    record: dict[str, Any] = {"gen_ai.request.model": "m"}
    apply_response(record, acc, streamed=True, chunk_count=1, first_ms=1)

    assert record["gen_ai.response.choices"][0]["message"]["content"] == "abcdef"


def test_replay_says_that_the_served_reply_is_cut(caplog: pytest.LogCaptureFixture) -> None:
    record = {
        "gen_ai.system": "openai",
        "gen_ai.request.model": "m",
        "gen_ai.response.choices": [
            {"index": 0, "message": {"role": "assistant", "content": "ab"},
             "finish_reason": "stop"},
        ],
        "status": "success",
        "extensions": {RESPONSE_TRUNCATED_EXT: "the reply is longer than 2 characters"},
    }
    with caplog.at_level(logging.WARNING):
        served = MockModelDispatcher([record])._next_response("openai")

    assert served.choices[0].message.content == "ab"
    assert "incomplete" in caplog.text
    assert "longer than 2 characters" in caplog.text
