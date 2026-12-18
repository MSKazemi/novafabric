"""Capture says when a recorded response was not a stream.

A record with neither this nor ``nova.streaming`` was made before capture said so, and
replay must not read its silence as "not streamed".
"""

from __future__ import annotations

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
SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "model-call.schema.json"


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


def _described(key: str) -> dict[str, Any]:
    schema = json.loads(SCHEMA.read_text())
    described: dict[str, Any] = schema["properties"]["extensions"]["properties"][key]
    return described
