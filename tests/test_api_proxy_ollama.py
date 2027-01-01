"""`nova api-proxy` reads Ollama's own API: prompt, reply, token counts, streamed or not.

The proxy read only OpenAI and Anthropic shapes, so a call to `/api/chat` kept no reply
and one to `/api/generate` kept no prompt either.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import _sdk_streams
from novafabric.cli._proxy_capsule import proxy_writer
from novafabric.policies.capture_level import CaptureLevel
from novafabric.proxy.api_proxy import ApiProxy

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
LOCAL = "http://localhost:11434"
#: An Ollama the URL registry does not know: another machine, another port.
ELSEWHERE = "http://gpu-box.invalid:8000"
NDJSON = "application/x-ndjson"
KEY = "sk-" + "ant-api03-" + "NOTAREAL0synthetic1value2for3tests"

CHAT = {"model": "llama3", "messages": [{"role": "user", "content": "hi"}]}
CHAT_REPLY = {"model": "llama3", "message": {"role": "assistant", "content": "ok"},
              "done": True, "done_reason": "stop", "prompt_eval_count": 3, "eval_count": 1}


@pytest.fixture(autouse=True)
def only_the_registry_names_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OLLAMA_HOST", "OLLAMA_BASE_URL", "NOVAFABRIC_URL_REGISTRY"):
        monkeypatch.delenv(name, raising=False)


def _ndjson(*objects: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(o).encode() + b"\n" for o in objects)


def _proxy(writer: CapsuleWriter, upstream: str, reply: bytes, *, status: int = 200,
           content_type: str = "application/json", fail: bool = False) -> ApiProxy:
    def handle(request: httpx.Request) -> httpx.Response:
        if fail:
            raise httpx.ConnectError("refused")
        return httpx.Response(status, content=reply, headers={"content-type": content_type})

    writer.open()
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0, upstream_url=upstream,
                     writer=writer, parent_span_id="0" * 16)
    proxy._client._transport = httpx.MockTransport(handle)
    proxy._client._mounts = {}
    return proxy


def _written(capsule: Path) -> dict[str, Any]:
    (line,) = (capsule / "model-calls.jsonl").read_text().splitlines()
    return json.loads(line)


def _record(
    tmp_path: Path, path: str, request: dict[str, Any], reply: bytes,
    upstream: str = LOCAL, **answer: Any,
) -> dict[str, Any]:
    proxy = _proxy(CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path), upstream, reply, **answer)
    proxy.serve_one_request_for_test(
        method="POST", path=path, headers={}, body=json.dumps(request).encode())
    return _written(tmp_path / RUN_ID)


def test_a_chat_reply_is_recorded_with_its_usage(tmp_path: Path) -> None:
    request = {**CHAT, "stream": False, "options": {"num_predict": 5, "temperature": 0.5}}

    record = _record(tmp_path, "/api/chat", request, json.dumps(CHAT_REPLY).encode())

    assert record["gen_ai.system"] == "ollama"
    assert record["gen_ai.request.messages"] == CHAT["messages"]
    assert record["gen_ai.request.max_tokens"] == 5
    assert record["gen_ai.request.temperature"] == 0.5
    (choice,) = record["gen_ai.response.choices"]
    assert choice["message"] == {"role": "assistant", "content": "ok"}
    assert record["gen_ai.response.finish_reasons"] == ["stop"]
    assert record["gen_ai.usage.input_tokens"] == 3
    assert record["gen_ai.usage.output_tokens"] == 1
    assert record["extensions"]["io.novafabric.api_surface"] == "ollama.chat"


def test_a_stream_is_the_default_and_its_pieces_are_joined(tmp_path: Path) -> None:
    reply = _ndjson(
        {"model": "llama3", "done": False,
         "message": {"role": "assistant", "content": "Hel", "thinking": "hm"}},
        {"model": "llama3", "done": False, "message": {
            "role": "assistant", "content": "lo",
            "tool_calls": [{"function": {"name": "f", "arguments": {"a": 1}}}]}},
        {**CHAT_REPLY, "message": {"role": "assistant", "content": ""}},
    )

    record = _record(tmp_path, "/api/chat", CHAT, reply, content_type=NDJSON)

    (choice,) = record["gen_ai.response.choices"]
    assert choice["message"]["content"] == "Hello"
    assert choice["message"]["tool_calls"] == [{"id": "", "name": "f", "arguments": {"a": 1}}]
    assert choice["finish_reason"] == "tool_calls"
    assert record["gen_ai.usage.output_tokens"] == 1
    assert record["nova.streaming"]["chunk_count"] == 3
    assert record["extensions"]["io.novafabric.ollama.thinking"] == "hm"


def test_generate_keeps_its_prompt_on_a_host_the_registry_does_not_know(tmp_path: Path) -> None:
    request = {"model": "llama3", "system": "be brief", "prompt": "hi"}
    reply = _ndjson(
        {"model": "llama3", "response": "o", "done": False},
        {"model": "llama3", "response": "k", "done": True, "done_reason": "length",
         "prompt_eval_count": 4, "eval_count": 2},
    )

    record = _record(tmp_path, "/api/generate", request, reply, ELSEWHERE, content_type=NDJSON)

    assert record["gen_ai.system"] == "ollama"
    assert record["gen_ai.operation.name"] == "text_completion"
    assert record["gen_ai.request.messages"] == [
        {"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "ok"
    assert record["gen_ai.response.finish_reasons"] == ["length"]
    assert record["gen_ai.usage.input_tokens"] == 4


def test_a_stream_without_its_last_object_is_marked_incomplete(tmp_path: Path) -> None:
    reply = _ndjson({"model": "llama3", "done": False,
                     "message": {"role": "assistant", "content": "Hel"}})

    record = _record(tmp_path, "/api/chat", CHAT, reply, content_type=NDJSON)

    assert record["gen_ai.response.choices"][0]["finish_reason"] is None
    assert record["extensions"]["io.novafabric.stream_complete"] is False
    assert record["nova.usage"] == {}


@pytest.mark.parametrize(
    ("answer", "error_type", "message"),
    [
        ({"status": 404}, "HTTPStatusError", "HTTP 404"),
        ({"fail": True}, "UpstreamError", "refused"),
    ],
)
def test_a_failed_call_keeps_the_prompt_and_says_why(
    tmp_path: Path, answer: dict[str, Any], error_type: str, message: str,
) -> None:
    request = {"model": "llama3", "prompt": "hi"}

    record = _record(tmp_path, "/api/generate", request, b'{"error": "no"}', ELSEWHERE, **answer)

    assert record["status"] == "error"
    assert record["gen_ai.request.messages"] == [{"role": "user", "content": "hi"}]
    assert record["gen_ai.response.choices"] == []
    assert record["error"]["type"] == error_type
    assert record["error"]["message"] == message


def test_another_api_on_the_same_path_keeps_its_openai_shaped_reply(tmp_path: Path) -> None:
    reply = json.dumps({"model": "m", "choices": [{
        "index": 0, "finish_reason": "stop",
        "message": {"role": "assistant", "content": "oa"}}]}).encode()

    record = _record(tmp_path, "/api/chat", CHAT, reply, ELSEWHERE)

    assert record["gen_ai.system"] == "unknown"
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "oa"
    assert "io.novafabric.api_surface" not in record["extensions"]


class _Sink:
    """What the server's handler gives :meth:`ApiProxy._relay_stream`."""

    def __init__(self) -> None:
        self.received = bytearray()

    def start(
        self, status: int, content_type: str | None,
        headers: list[tuple[str, str]], length: int | None,
    ) -> None:
        self.status = status

    def write(self, data: bytes) -> None:
        self.received.extend(data)

    def end(self) -> None:
        pass


def test_a_request_that_says_stream_true_is_recorded_through_the_relay(tmp_path: Path) -> None:
    reply = _ndjson(
        {"model": "llama3", "done": False, "message": {"role": "assistant", "content": "o"}},
        {**CHAT_REPLY, "message": {"role": "assistant", "content": "k"}},
    )
    proxy = _proxy(CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path), LOCAL, reply,
                   content_type=NDJSON)
    sink = _Sink()

    proxy._relay_stream("/api/chat", {}, json.dumps({**CHAT, "stream": True}).encode(), sink)

    assert bytes(sink.received) == reply  # the client gets the upstream's bytes
    record = _written(tmp_path / RUN_ID)
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "ok"
    assert record["gen_ai.usage.input_tokens"] == 3


def test_outside_a_capture_the_record_is_redacted(tmp_path: Path) -> None:
    request = {"model": "llama3", "stream": False,
               "messages": [{"role": "user", "content": KEY}]}
    reply = {**CHAT_REPLY, "message": {"role": "assistant", "content": f"key {KEY}",
                                       "thinking": KEY}}
    capsule = tmp_path / "cap"
    proxy = _proxy(proxy_writer(capsule), LOCAL, json.dumps(reply).encode())

    _status, seen, _type = proxy.serve_one_request_for_test(
        method="POST", path="/api/chat", headers={}, body=json.dumps(request).encode())

    assert KEY not in (capsule / "model-calls.jsonl").read_text()
    assert KEY.encode() in seen  # the client still gets the reply as sent


@pytest.mark.parametrize("level", list(CaptureLevel))
def test_a_capture_level_treats_ollama_as_it_treats_openai(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: CaptureLevel,
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level.value)
    openai = {"model": "m", "choices": [{
        "index": 0, "finish_reason": "stop", "message": CHAT_REPLY["message"]}]}

    ollama = _record(tmp_path / "ollama", "/api/chat", {**CHAT, "stream": False},
                     json.dumps(CHAT_REPLY).encode())
    other = _record(tmp_path / "openai", "/v1/chat/completions", CHAT,
                    json.dumps(openai).encode(), "https://api.openai.com")

    for key in ("gen_ai.request.messages", "gen_ai.response.choices"):
        assert ollama[key] == other[key]


@pytest.mark.parametrize("stream", [False, True])
def test_a_reply_past_the_hooks_limit_is_kept_whole_and_still_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stream: bool,
) -> None:
    monkeypatch.setattr(_sdk_streams, "MAX_FOLDED_CHARS", 64)
    text = "a " * 100 + f"and {KEY}"
    final = {**CHAT_REPLY, "message": {"role": "assistant", "content": text}}
    reply = _ndjson(final) if stream else json.dumps(final).encode()
    capsule = tmp_path / "cap"
    proxy = _proxy(proxy_writer(capsule), LOCAL, reply)

    proxy.serve_one_request_for_test(
        method="POST", path="/api/chat", headers={},
        body=json.dumps({**CHAT, "stream": stream}).encode())

    record = _written(capsule)
    content = record["gen_ai.response.choices"][0]["message"]["content"]
    assert content == "a " * 100 + "and [REDACTED:anthropic-api-key]"
    assert "io.novafabric.response_truncated" not in record["extensions"]
