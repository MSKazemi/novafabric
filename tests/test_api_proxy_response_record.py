"""`nova api-proxy` records the reply and the usage of a call (ADR-0026: captured fully).

Seen with live calls on 2026-12-10: a non-streamed reply was recorded as request, id and
model only, and a Claude Code call's 18,497 cache-write tokens were nowhere in its record.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.api_proxy import ApiProxy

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
    assert "nova.usage" not in record


def test_a_reply_that_is_not_json_still_leaves_a_record(tmp_path: Path) -> None:
    record = relay(tmp_path, ANTHROPIC, b"<html>bad gateway</html>", status=502)

    assert record["status"] == "error"
    assert record["gen_ai.response.choices"] == []
