"""OpenAI Responses API requests are recorded in ``gen_ai.request.messages``.

``instructions`` becomes a leading system message, a string ``input`` a user
message, and a list ``input`` is kept item by item -- on the SDK hook, the wire
extractor and ``nova api-proxy`` alike.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._openai import OpenAIHook
from novafabric.capture.hooks._otel_genai import extract_request_attributes
from novafabric.proxy.api_proxy import ApiProxy
from novafabric.replay._contract import tool_result_messages

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
ITEMS = [
    {"role": "user", "content": "hi"},
    {"type": "function_call", "call_id": "call_1", "name": "f", "arguments": "{}"},
    {"type": "function_call_output", "call_id": "call_1", "output": "42"},
]
SYSTEM = {"role": "system", "content": "Be brief."}


def _writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return writer


def _record(tmp_path: Path) -> dict[str, Any]:
    (line,) = (tmp_path / RUN_ID / "model-calls.jsonl").read_text().splitlines()
    return json.loads(line)


@pytest.mark.parametrize("url", [
    "https://api.openai.com/v1/responses",
    "https://x.openai.azure.com/openai/responses?api-version=2025-04-01",
])
def test_the_wire_extractor_reads_instructions_and_input(url: str) -> None:
    attrs = extract_request_attributes(
        {"model": "m", "instructions": "Be brief.", "input": ITEMS}, url=url)

    assert attrs["gen_ai.request.messages"] == [SYSTEM, *ITEMS]
    assert tool_result_messages(attrs["gen_ai.request.messages"]) == {"call_1": "42"}


@pytest.mark.parametrize("path", ["embeddings", "moderations", "audio/speech"])
def test_input_of_another_endpoint_is_not_a_message_list(path: str) -> None:
    attrs = extract_request_attributes(
        {"model": "m", "input": "text", "instructions": "calm"},
        url=f"https://api.openai.com/v1/{path}")

    assert attrs["gen_ai.request.messages"] == []


@pytest.mark.parametrize("fail", [False, True])
def test_the_sdk_hook_records_the_request(tmp_path: Path, fail: bool) -> None:
    hook = OpenAIHook(_writer(tmp_path), "0" * 16)

    def create(**_: Any) -> Any:
        if fail:
            raise RuntimeError("boom")
        return {"id": "resp_1", "model": "m", "status": "completed", "output": []}

    kwargs = {"model": "m", "instructions": "Be brief.", "input": "hi"}
    base = "https://api.openai.com/v1/"
    if fail:
        with pytest.raises(RuntimeError):
            hook._intercept_surface("responses", create, base, kwargs)
    else:
        hook._intercept_surface("responses", create, base, kwargs)

    assert _record(tmp_path)["gen_ai.request.messages"] == [
        SYSTEM, {"role": "user", "content": "hi"}]


def test_api_proxy_records_the_request(tmp_path: Path) -> None:
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0,
                     upstream_url="https://api.openai.com", writer=_writer(tmp_path),
                     parent_span_id="0" * 16)
    response = MagicMock(status_code=200, content=b"{}",
                         headers={"content-type": "application/json"})
    body = {"model": "m", "instructions": "Be brief.", "input": ITEMS}
    with patch("httpx.Client.post", return_value=response):
        proxy.serve_one_request_for_test(method="POST", path="/v1/responses", headers={},
                                         body=json.dumps(body).encode())

    assert _record(tmp_path)["gen_ai.request.messages"] == [SYSTEM, *ITEMS]


def test_api_proxy_records_max_output_tokens(tmp_path: Path) -> None:
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0,
                     upstream_url="https://api.openai.com", writer=_writer(tmp_path),
                     parent_span_id="0" * 16)
    response = MagicMock(status_code=200, content=b"{}",
                         headers={"content-type": "application/json"})
    body = {"model": "m", "input": "hi", "max_output_tokens": 64}
    with patch("httpx.Client.post", return_value=response):
        proxy.serve_one_request_for_test(method="POST", path="/v1/responses", headers={},
                                         body=json.dumps(body).encode())

    assert _record(tmp_path)["gen_ai.request.max_tokens"] == 64


@pytest.mark.parametrize(("path", "value"), [("responses", True), ("embeddings", 64)])
def test_max_output_tokens_is_not_read(path: str, value: Any) -> None:
    attrs = extract_request_attributes(
        {"model": "m", "input": "hi", "max_output_tokens": value},
        url=f"https://api.openai.com/v1/{path}")

    assert "gen_ai.request.max_tokens" not in attrs


def test_an_inline_input_image_is_stored_as_a_media_reference(tmp_path: Path) -> None:
    data = base64.b64encode(b"\x89PNG fake").decode()
    part = {"type": "input_image", "image_url": f"data:image/png;base64,{data}"}
    _writer(tmp_path).append_model_call(
        {"gen_ai.request.messages": [{"role": "user", "content": [part]}]})

    (stored,) = _record(tmp_path)["gen_ai.request.messages"][0]["content"]
    assert stored["media"]["media_type"] == "image/png"
    assert data not in (tmp_path / RUN_ID / "model-calls.jsonl").read_text()
