"""Capture says when a recorded response was not a stream.

A record with neither this nor ``nova.streaming`` was made before capture said so, and
replay must not read its silence as "not streamed".
"""

from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.hooks._ollama import OllamaAccumulator, apply_response
from novafabric.capture.hooks._openai import OpenAIHook

MARKER = "io.novafabric.streamed"
REPO = Path(__file__).resolve().parents[2]
SCHEMA = REPO / "schemas" / "model-call.schema.json"
#: The schema an installed CLI validates capsules against.
IN_FORCE = REPO / "src" / "novafabric" / "schemas" / "model-call.schema.json"
GOLDEN = REPO / "tests" / "fixtures" / "streamed-replay"


def ns(value: Any) -> Any:
    if isinstance(value, dict):
        return types.SimpleNamespace(**{k: ns(v) for k, v in value.items()})
    if isinstance(value, list):
        return [ns(v) for v in value]
    return value


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    w = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    w.open()
    return w


def _only(writer: CapsuleWriter) -> dict[str, Any]:
    (line,) = (writer.capsule_dir / "model-calls.jsonl").read_text().splitlines()
    record: dict[str, Any] = json.loads(line)
    return record


CHAT = ns({"id": "r", "model": "m", "usage": None, "choices": [
    {"index": 0, "message": {"role": "assistant", "content": "hi", "tool_calls": None},
     "finish_reason": "stop"}]})
RESPONSES = ns({"id": "r", "model": "m", "status": "completed", "error": None,
                "incomplete_details": None, "usage": None, "output": [
                    {"type": "message", "role": "assistant",
                     "content": [{"type": "output_text", "text": "hi"}]}]})
MESSAGE = ns({"id": "m1", "model": "m", "stop_reason": "end_turn",
              "usage": {"input_tokens": 1, "output_tokens": 1},
              "content": [{"type": "text", "text": "hi"}]})


def test_a_chat_response_is_marked_not_streamed(writer: CapsuleWriter) -> None:
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    hook._intercept(lambda **kw: CHAT, "", model="m", messages=[])
    record = _only(writer)
    assert record["extensions"][MARKER] is False
    jsonschema.validate(record["extensions"][MARKER], _described(MARKER))


def test_a_responses_reply_is_marked_not_streamed(writer: CapsuleWriter) -> None:
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    ask = {"model": "m", "input": "q"}
    hook._intercept_surface("responses", lambda **kw: RESPONSES, "", ask)
    assert _only(writer)["extensions"][MARKER] is False


def test_an_anthropic_message_is_marked_not_streamed(writer: CapsuleWriter) -> None:
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    hook._intercept(lambda **kw: MESSAGE, model="m", messages=[], max_tokens=5)
    assert _only(writer)["extensions"][MARKER] is False


@pytest.mark.parametrize("streamed", [False, True], ids=["plain", "streamed"])
def test_an_ollama_record_is_marked_only_when_it_was_not_streamed(streamed: bool) -> None:
    acc = OllamaAccumulator("ollama.chat")
    acc.add({"model": "m", "message": {"role": "assistant", "content": "hi"}, "done": True})
    record: dict[str, Any] = {}
    apply_response(record, acc, streamed=streamed, chunk_count=1, first_ms=None)
    assert record["extensions"].get(MARKER) is (None if streamed else False)


def test_a_stream_that_failed_to_start_is_not_marked(writer: CapsuleWriter) -> None:
    def refuse(**kwargs: Any) -> Any:
        raise ConnectionError("no")

    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    with pytest.raises(ConnectionError):
        hook._intercept(refuse, "", model="m", messages=[], stream=True)
    assert MARKER not in _only(writer).get("extensions", {})


# A call that asked for a stream is never marked, whatever came back.


@pytest.mark.parametrize(("surface", "reply"), [("chat", CHAT), ("responses", RESPONSES)])
def test_a_stream_that_was_not_recognised_as_one_is_not_marked(
    writer: CapsuleWriter, surface: str, reply: Any
) -> None:
    """``stream=True`` answered by an object that is no SDK stream: recorded whole,
    with no stream information."""
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    hook._intercept_surface(surface, lambda **kw: reply, "", {"model": "m", "stream": True})
    record = _only(writer)
    assert record["gen_ai.response.choices"] and "nova.streaming" not in record
    assert MARKER not in record["extensions"]


def test_an_async_stream_that_was_not_recognised_as_one_is_not_marked(
    writer: CapsuleWriter,
) -> None:
    async def create(**kwargs: Any) -> Any:
        return CHAT

    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    asyncio.run(hook._intercept_async("chat", create, "", {"model": "m", "stream": True}))
    assert MARKER not in _only(writer)["extensions"]


def test_a_stream_asked_through_extra_body_is_not_marked(writer: CapsuleWriter) -> None:
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    hook._intercept(lambda **kw: CHAT, "", model="m", messages=[],
                    extra_body={"stream": True})
    assert MARKER not in _only(writer)["extensions"]


def _sse_client(events: list[dict[str, Any]]) -> Any:
    openai = pytest.importorskip("openai")
    import httpx

    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"

    def answer(request: Any) -> Any:
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=body.encode())

    return openai.OpenAI(api_key="sk-test", max_retries=0,
                         http_client=httpx.Client(transport=httpx.MockTransport(answer)))


@pytest.fixture
def installed(writer: CapsuleWriter) -> Any:
    pytest.importorskip("openai")
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    hook.install()
    yield hook
    hook.uninstall()


def test_the_chat_stream_helper_records_a_streamed_call(
    installed: OpenAIHook, writer: CapsuleWriter
) -> None:
    chunk = {"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": "m"}
    client = _sse_client([
        {**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "content": "hi"},
                               "finish_reason": None}]},
        {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ])
    with client.chat.completions.stream(model="m", messages=[]) as stream:
        for _ in stream:
            pass
    record = _only(writer)
    assert record["nova.streaming"]["streamed"] is True
    assert MARKER not in record["extensions"]


def test_the_responses_stream_helper_records_a_streamed_call(
    installed: OpenAIHook, writer: CapsuleWriter
) -> None:
    response = {"id": "r", "object": "response", "created_at": 0, "model": "m",
                "output": [], "parallel_tool_calls": False, "tool_choice": "auto",
                "tools": [], "status": "in_progress"}
    message = {"id": "i1", "type": "message", "role": "assistant", "status": "completed",
               "content": [{"type": "output_text", "text": "hi", "annotations": []}]}
    client = _sse_client([
        {"type": "response.created", "sequence_number": 0, "response": response},
        {"type": "response.completed", "sequence_number": 1,
         "response": {**response, "status": "completed", "output": [message]}},
    ])
    with client.responses.stream(model="m", input="q") as stream:
        for _ in stream:
            pass
    record = _only(writer)
    assert record["nova.streaming"]["streamed"] is True
    assert MARKER not in record["extensions"]


# ── golden records ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(("name", "valid"), [
    ("marked-not-streamed", True), ("invalid-streamed-marker", False),
])
def test_the_schema_takes_the_marker_only_as_a_boolean(name: str, valid: bool) -> None:
    record = json.loads((GOLDEN / f"{name}.model-calls.jsonl").read_text())
    errors = list(jsonschema.Draft202012Validator(
        json.loads(IN_FORCE.read_text())).iter_errors(record))
    if valid:
        assert errors == []
    else:
        assert [list(e.path) for e in errors] == [["extensions", MARKER]], errors


def _described(key: str) -> dict[str, Any]:
    schema = json.loads(SCHEMA.read_text())
    described: dict[str, Any] = schema["properties"]["extensions"]["properties"][key]
    return described
