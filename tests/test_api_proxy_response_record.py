"""`nova api-proxy` records the reply and the usage of a call (ADR-0026: captured fully).

Seen with live calls on 2026-12-10: a non-streamed reply was recorded as request, id and
model only, and a Claude Code call's 18,497 cache-write tokens were nowhere in its record.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.api_proxy import ApiProxy, _merge_streaming_response

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
ANTHROPIC = ("https://api.anthropic.com", "/v1/messages")
OPENAI = ("https://api.openai.com", "/v1/chat/completions")
USAGE = {"input_tokens": 2, "output_tokens": 4, "cache_creation_input_tokens": 18497,
         "cache_read_input_tokens": 30}


def relay(tmp_path: Path, target: tuple[str, str], body: bytes, *,
          content_type: str = "application/json", status: int = 200) -> dict[str, Any]:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0, upstream_url=target[0],
                     writer=writer, parent_span_id="0" * 16)
    response = MagicMock(status_code=status, content=body,
                         headers={"content-type": content_type})
    request = json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]})
    with patch("httpx.Client.post", return_value=response):
        proxy.serve_one_request_for_test(method="POST", path=target[1], headers={},
                                         body=request.encode())
    (line,) = (tmp_path / RUN_ID / "model-calls.jsonl").read_text().splitlines()
    return json.loads(line)


def test_a_non_streamed_claude_reply_is_recorded(tmp_path: Path) -> None:
    body = json.dumps({
        "id": "msg_1", "model": "claude-x", "type": "message", "role": "assistant",
        "content": [{"type": "text", "text": "Looking."},
                    {"type": "tool_use", "id": "toolu_1", "name": "f", "input": {"a": 1}}],
        "stop_reason": "tool_use", "usage": USAGE,
    }).encode()

    record = relay(tmp_path, ANTHROPIC, body)

    (choice,) = record["gen_ai.response.choices"]
    assert choice["message"]["content"] == "Looking."
    assert choice["message"]["tool_calls"] == [{"id": "toolu_1", "name": "f", "arguments": {"a": 1}}]
    assert record["gen_ai.response.finish_reasons"] == ["tool_calls"]
    assert record["gen_ai.usage.input_tokens"] == 2
    assert record["gen_ai.usage.output_tokens"] == 4
    assert record["nova.usage"]["cache_write_tokens"] == 18497
    assert record["nova.usage"]["cached_tokens"] == 30


def test_a_non_streamed_openai_reply_is_recorded(tmp_path: Path) -> None:
    body = json.dumps({
        "id": "c1", "model": "gpt-x",
        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": "call_1", "type": "function",
                            "function": {"name": "f", "arguments": '{"a": 1}'}}]}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7},
    }).encode()

    record = relay(tmp_path, OPENAI, body)

    (choice,) = record["gen_ai.response.choices"]
    assert choice["message"]["tool_calls"] == [{"id": "call_1", "name": "f", "arguments": {"a": 1}}]
    assert record["gen_ai.response.finish_reasons"] == ["tool_calls"]
    assert record["gen_ai.usage.input_tokens"] == 11
    assert record["gen_ai.usage.output_tokens"] == 7
    assert record["nova.usage"]["input_tokens"] == 11


def test_a_streamed_claude_reply_keeps_its_cache_tokens(tmp_path: Path) -> None:
    start = {k: v for k, v in USAGE.items() if k != "output_tokens"}
    events = [
        {"type": "message_start", "message": {"id": "msg_1", "model": "claude-x",
                                              "usage": {**start, "output_tokens": 1}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "text_delta", "text": "OK"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
         "usage": {"output_tokens": 4}},
    ]
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()

    record = relay(tmp_path, ANTHROPIC, body, content_type="text/event-stream")

    assert record["gen_ai.usage.input_tokens"] == 2
    assert record["gen_ai.usage.output_tokens"] == 4
    assert record["nova.usage"]["cache_write_tokens"] == 18497
    assert record["nova.usage"]["cached_tokens"] == 30


def test_an_error_body_adds_no_reply_and_no_usage(tmp_path: Path) -> None:
    body = json.dumps({"type": "error", "error": {"type": "not_found_error",
                                                  "message": "no such model"}}).encode()

    record = relay(tmp_path, ANTHROPIC, body, status=404)

    assert record["status"] == "error"
    assert record["gen_ai.response.choices"] == []
    assert record["nova.usage"] == {}


def test_a_reply_that_is_not_json_still_leaves_a_record(tmp_path: Path) -> None:
    record = relay(tmp_path, ANTHROPIC, b"<html>bad gateway</html>", status=502)

    assert record["status"] == "error"
    assert record["gen_ai.response.choices"] == []


@pytest.mark.parametrize("system", ["openai", "anthropic"])
def test_merging_a_long_stream_takes_time_in_proportion_to_its_length(system: str) -> None:
    """A stop records streams of any length. Joining each piece to the text so far copied
    the whole text each time: 8 MB took 10 s."""
    pieces, piece = 20_000, "x" * 200
    if system == "openai":
        event: dict[str, Any] = {"choices": [{"index": 0, "delta": {"content": piece}}]}
    else:
        event = {"type": "content_block_delta", "index": 0,
                 "delta": {"type": "text_delta", "text": piece}}
    line = json.dumps(event).encode()
    body = (b"data: " + line + b"\n\n") * pieces

    started = time.thread_time()
    for _ in range(pieces):
        json.loads(line)
    reading = time.thread_time() - started
    started = time.thread_time()
    merged = _merge_streaming_response(body, system)
    merging = time.thread_time() - started

    text = (merged["choices"][0]["message"]["content"] if system == "openai"
            else merged["content"][0]["text"])
    assert text == piece * pieces
    # Relative to reading the same events, so that a slow computer does not matter.
    assert merging < 10 * reading


def test_every_streamed_text_is_joined_in_order() -> None:
    def openai(**delta: Any) -> dict[str, Any]:
        return {"choices": [{"index": 0, "delta": delta}]}

    def call(name: str, arguments: str) -> dict[str, Any]:
        return openai(tool_calls=[
            {"index": 0, "id": "call_1", "function": {"name": name, "arguments": arguments}}
        ])

    def merge(system: str, *events: dict[str, Any]) -> dict[str, Any]:
        body = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)
        return _merge_streaming_response(body, system)

    [choice] = merge("openai", openai(role="assistant"), openai(content="a"), call("get_", '{"a"'),
                     openai(content="b"), call("it", ":1}"))["choices"]
    assert choice["message"] == {
        "role": "assistant", "content": "ab",
        "tool_calls": [{"id": "call_1", "type": "function",
                        "function": {"name": "get_it", "arguments": '{"a":1}'}}],
    }
    [refused] = merge("openai", openai(refusal="I "), openai(refusal="cannot"))["choices"]
    assert refused["message"] == {"role": "assistant", "content": None, "refusal": "I cannot"}

    def block(index: int, **fields: Any) -> dict[str, Any]:
        return {"type": "content_block_start", "index": index, "content_block": fields}

    def delta(index: int, **fields: Any) -> dict[str, Any]:
        return {"type": "content_block_delta", "index": index, "delta": fields}

    assert merge(
        "anthropic",
        block(0, type="text", text="a"), delta(0, type="text_delta", text="b"),
        block(1, type="tool_use", id="t1", name="f", input={}),
        delta(1, type="input_json_delta", partial_json='{"a"'),
        delta(0, type="text_delta", text="c"),
        delta(1, type="input_json_delta", partial_json=":1}"),
        block(2, type="tool_use", id="t2", name="g", input={"kept": True}),
        block(3, type="text"),
    )["content"] == [
        {"type": "text", "text": "abc"},
        {"type": "tool_use", "id": "t1", "name": "f", "input": {"a": 1}},
        {"type": "tool_use", "id": "t2", "name": "g", "input": {"kept": True}},
        {"type": "text", "text": ""},
    ]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_answer_is_a_failed_call(tmp_path: Path, status: int) -> None:
    """The proxy does not follow redirects, so the model gave no answer to this call."""
    record = relay(tmp_path, OPENAI, b"", status=status)

    assert record["status"] == "error"


@pytest.mark.parametrize("streamed", [False, True], ids=["buffered", "sse"])
@pytest.mark.parametrize(("raw", "canonical"), [("model_length", "length"), ("eos", "stop")])
def test_a_providers_own_finish_reason_is_recorded_as_a_schema_value(
    tmp_path: Path, raw: str, canonical: str, streamed: bool
) -> None:
    choice: dict[str, Any] = {"index": 0, "finish_reason": raw}
    reply: dict[str, Any] = {"id": "c1", "model": "gpt-x", "choices": [choice]}
    if streamed:
        choice["delta"] = {"content": "hi"}
        body = f"data: {json.dumps(reply)}\n\ndata: [DONE]\n\n".encode()
        record = relay(tmp_path, OPENAI, body, content_type="text/event-stream")
    else:
        choice["message"] = {"role": "assistant", "content": "hi"}
        record = relay(tmp_path, OPENAI, json.dumps(reply).encode())

    assert record["gen_ai.response.choices"][0]["finish_reason"] == canonical
    assert record["gen_ai.response.finish_reasons"] == [canonical]
    assert record["extensions"]["io.novafabric.provider_finish_reasons"] == [raw]
