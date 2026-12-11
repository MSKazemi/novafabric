"""`nova api-proxy` folds an OpenAI Responses API reply (``output`` items) into the record."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.api_proxy import ApiProxy

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
USAGE = {
    "input_tokens": 36, "output_tokens": 87, "total_tokens": 123,
    "input_tokens_details": {"cached_tokens": 12},
    "output_tokens_details": {"reasoning_tokens": 64},
}
MESSAGE = {"type": "message", "role": "assistant",
           "content": [{"type": "output_text", "text": "Looking.", "annotations": []}]}
CALL = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "f",
        "arguments": '{"a": 1}'}
RESPONSE = {
    "id": "resp_1", "object": "response", "model": "gpt-x", "status": "completed",
    "output": [{"type": "reasoning", "summary": []}, MESSAGE, CALL], "usage": USAGE,
}


def relay(tmp_path: Path, body: bytes, *, content_type: str = "application/json",
          ) -> dict[str, Any]:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0,
                     upstream_url="https://api.openai.com", writer=writer,
                     parent_span_id="0" * 16)
    response = MagicMock(status_code=200, content=body,
                         headers={"content-type": content_type})
    with patch("httpx.Client.post", return_value=response):
        proxy.serve_one_request_for_test(method="POST", path="/v1/responses", headers={},
                                         body=b'{"model": "gpt-x", "input": "hi"}')
    (line,) = (tmp_path / RUN_ID / "model-calls.jsonl").read_text().splitlines()
    return json.loads(line)


def sse(*events: dict[str, Any]) -> bytes:
    return "".join(
        f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events
    ).encode()


def assert_folded(record: dict[str, Any]) -> None:
    (choice,) = record["gen_ai.response.choices"]
    assert choice["message"]["content"] == "Looking."
    assert choice["message"]["tool_calls"] == [
        {"id": "call_1", "name": "f", "arguments": {"a": 1}}]
    assert record["gen_ai.response.finish_reasons"] == ["tool_calls"]
    assert record["gen_ai.response.id"] == "resp_1"
    assert record["gen_ai.response.model"] == "gpt-x"
    assert record["gen_ai.usage.input_tokens"] == 36
    assert record["gen_ai.usage.output_tokens"] == 87
    assert record["nova.usage"] == {
        "input_tokens": 36, "output_tokens": 87, "total_tokens": 123,
        "cached_tokens": 12, "reasoning_tokens": 64}


def test_a_non_streamed_response_is_folded(tmp_path: Path) -> None:
    record = relay(tmp_path, json.dumps(RESPONSE).encode())

    assert_folded(record)
    assert record["status"] == "success"
    assert record["extensions"]["io.novafabric.response_status"]["status"] == "completed"


def test_a_streamed_response_is_folded(tmp_path: Path) -> None:
    body = sse(
        {"type": "response.created",
         "response": {"id": "resp_1", "model": "gpt-x", "status": "in_progress", "output": []}},
        {"type": "response.output_text.delta", "delta": "Look"},
        {"type": "response.output_text.delta", "delta": "ing."},
        {"type": "response.output_item.done", "item": CALL},
        {"type": "response.completed", "response": RESPONSE},
    )

    assert_folded(relay(tmp_path, body, content_type="text/event-stream"))


def test_a_stream_without_a_terminal_event_keeps_what_arrived(tmp_path: Path) -> None:
    body = sse(
        {"type": "response.created",
         "response": {"id": "resp_1", "model": "gpt-x", "status": "in_progress", "output": []}},
        {"type": "response.output_text.delta", "delta": "Look"},
        {"type": "response.output_item.done", "item": CALL},
    )

    record = relay(tmp_path, body, content_type="text/event-stream")

    (choice,) = record["gen_ai.response.choices"]
    assert choice["message"]["content"] == "Look"
    assert choice["message"]["tool_calls"][0]["id"] == "call_1"
    assert choice["finish_reason"] is None
    assert "gen_ai.response.finish_reasons" not in record
    assert "nova.usage" not in record
    assert "io.novafabric.response_status" not in record["extensions"]


def test_a_failed_response_is_an_error(tmp_path: Path) -> None:
    body = json.dumps({
        "id": "resp_1", "object": "response", "model": "gpt-x", "status": "failed",
        "output": [], "error": {"code": "server_error", "message": "boom"},
    }).encode()

    record = relay(tmp_path, body)

    assert record["status"] == "error"
    assert record["error"]["type"] == "server_error"
    assert record["error"]["message"] == "boom"


def test_a_stream_error_event_is_an_error(tmp_path: Path) -> None:
    body = sse({"type": "error", "code": "server_error", "message": "boom"})

    record = relay(tmp_path, body, content_type="text/event-stream")

    assert record["status"] == "error"
    assert record["error"]["message"] == "boom"
    assert record["extensions"]["io.novafabric.stream_error_event"]["code"] == "server_error"
