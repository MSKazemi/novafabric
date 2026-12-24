"""An OpenAI chat refusal is recorded and served back by mocked replay."""

from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path
from typing import Any

import jsonschema

from novafabric.capture._content_policy import ContentRetention, RunContentPolicy
from novafabric.capture._content_projection import apply_content_policy
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._openai import OpenAIHook, responses_choice
from novafabric.capture.hooks._sdk_streams import (
    REFUSAL_EXT,
    OpenAIResponsesStreamAccumulator,
)
from novafabric.proxy.api_proxy import ApiProxy, _merge_openai_streaming_response
from novafabric.replay._dispatcher import _openai_chat_chunks, _openai_chat_payload

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
NO = "I can't help with that."
SCHEMA = json.loads(
    (Path(__file__).parents[2] / "src/novafabric/schemas/model-call.schema.json").read_text()
)
REQUEST: dict[str, Any] = {"model": "gpt-4o", "messages": [{"role": "user", "content": "q"}]}


def ns(value: Any) -> Any:
    if isinstance(value, dict):
        return types.SimpleNamespace(**{k: ns(v) for k, v in value.items()})
    if isinstance(value, list):
        return [ns(v) for v in value]
    return value


def completion(content: str | None, refusal: str | None) -> Any:
    return ns({"id": "c1", "model": "gpt-4o", "usage": None, "choices": [{
        "index": 0, "finish_reason": "stop",
        "message": {"role": "assistant", "content": content, "refusal": refusal,
                    "tool_calls": None}}]})


def chunk(delta: dict[str, Any], finish: str | None = None) -> Any:
    return ns({"id": "c1", "model": "gpt-4o", "usage": None,
               "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})


CHUNKS = [
    chunk({"role": "assistant", "content": None, "refusal": ""}),
    chunk({"refusal": NO[:5]}),
    chunk({"refusal": NO[5:]}),
    chunk({}, "stop"),
]


def capture(tmp_path: Path, mode: str, reply: Any) -> dict[str, Any]:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    hook = OpenAIHook(writer, "0" * 16)

    class Stream:
        def __init__(self) -> None:
            self.items = list(reply) if isinstance(reply, list) else []

        def __iter__(self) -> Any:
            return self

        def __next__(self) -> Any:
            if not self.items:
                raise StopIteration
            return self.items.pop(0)

        def close(self) -> None:
            pass

    if mode == "sync":
        hook._intercept(lambda **_: reply, "", **REQUEST)
    elif mode == "stream":
        list(hook._intercept(lambda **_: Stream(), "", stream=True, **REQUEST))
    else:
        async def call(**_: Any) -> Any:
            return reply

        asyncio.run(hook._intercept_async("chat", call, "", dict(REQUEST)))
    (line,) = (writer.capsule_dir / "model-calls.jsonl").read_text().splitlines()
    record: dict[str, Any] = json.loads(line)
    return record


def check(record: dict[str, Any]) -> None:
    jsonschema.validate(record, SCHEMA)
    assert record["extensions"][REFUSAL_EXT] == [[0, NO]]
    assert record["gen_ai.response.choices"][0]["message"]["content"] is None
    served = _openai_chat_payload(record)["choices"][0]["message"]
    assert (served["refusal"], served["content"]) == (NO, None)


def test_sync_refusal_is_recorded_and_served(tmp_path: Path) -> None:
    check(capture(tmp_path, "sync", completion(None, NO)))


def test_async_refusal_is_recorded_and_served(tmp_path: Path) -> None:
    check(capture(tmp_path, "async", completion(None, NO)))


def test_streamed_refusal_is_recorded_and_served_as_a_stream(tmp_path: Path) -> None:
    record = capture(tmp_path, "stream", CHUNKS)
    check(record)
    deltas = [c.choices[0].delta for c in _openai_chat_chunks(record, include_usage=False)]
    assert [d.refusal for d in deltas if getattr(d, "refusal", None)] == [NO]
    assert not any(getattr(d, "content", None) for d in deltas)


def test_an_answered_call_records_and_serves_no_refusal(tmp_path: Path) -> None:
    record = capture(tmp_path, "sync", completion("hi", None))
    assert REFUSAL_EXT not in record["extensions"]
    assert "refusal" not in _openai_chat_payload(record)["choices"][0]["message"]


def test_proxy_stream_merge_keeps_a_refusal() -> None:
    def sse(delta: dict[str, Any]) -> str:
        return "data: " + json.dumps({"choices": [{"index": 0, "delta": delta}]}) + "\n\n"

    body = "".join(sse(d) for d in (
        {"role": "assistant", "content": None, "refusal": ""},
        {"refusal": NO[:5]}, {"refusal": NO[5:]},
    )).encode()
    message = _merge_openai_streaming_response(body)["choices"][0]["message"]
    assert message == {"role": "assistant", "content": None, "refusal": NO}


def test_unfinished_responses_stream_keeps_a_refusal() -> None:
    acc = OpenAIResponsesStreamAccumulator()
    acc.add(ns({"type": "response.refusal.delta", "output_index": 0, "delta": NO}))
    choice, _ = responses_choice(acc.response())
    assert choice is not None
    assert choice["message"]["content"] == NO
    assert choice["finish_reason"] is None


def test_proxy_record_keeps_a_non_streamed_refusal_out_of_the_message(tmp_path: Path) -> None:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0,
                     upstream_url="https://api.openai.com", writer=writer,
                     parent_span_id="0" * 16)
    reply = {"id": "c1", "model": "gpt-4o", "choices": [{
        "index": 0, "finish_reason": "stop",
        "message": {"role": "assistant", "content": None, "refusal": NO}}]}
    proxy._record_call(
        request_body=json.dumps(REQUEST).encode(),
        request_url="https://api.openai.com/v1/chat/completions",
        response_body=json.dumps(reply).encode(), response_status=200,
        content_type="application/json", started_at="2026-01-01T00:00:00.000000Z",
        duration_ms=1, upstream_error=None,
    )
    (line,) = (writer.capsule_dir / "model-calls.jsonl").read_text().splitlines()
    check(json.loads(line))


def test_minimized_retention_withholds_the_refusal(tmp_path: Path) -> None:
    record = capture(tmp_path, "sync", completion(None, NO))
    stored, _ = apply_content_policy(record, RunContentPolicy(ContentRetention.MINIMIZED))
    assert NO not in json.dumps(stored)
