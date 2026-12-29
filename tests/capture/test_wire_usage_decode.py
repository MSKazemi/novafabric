"""Generic-wire records carry the usage and finish reason of the recorded reply.

A raw ``httpx``/``requests`` call to a model host (no SDK) kept the response body but
recorded zero tokens and no finish reason, so ``nova cost estimate`` priced a real call
at $0.00. The counts are now read from the body capture already holds (Anthropic
Messages and OpenAI Chat Completions shapes, buffered and SSE).
"""

from __future__ import annotations

import gzip
import json
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import _wire_body, install_all, uninstall_all
from novafabric.capture.hooks._wire_body import (
    WIRE_RESPONSE_EXT,
    WireBodySink,
    apply_response,
)

httpx = pytest.importorskip("httpx")
requests = pytest.importorskip("requests")

SCHEMA = json.loads(
    (Path(__file__).parents[2] / "src/novafabric/schemas/model-call.schema.json").read_text())
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
OPENAI_URL = "https://api.openai.com/v1/chat/completions"

ANTHROPIC_BODY: dict[str, Any] = {
    "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-4-5",
    "content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn",
    "usage": {"input_tokens": 11, "output_tokens": 7,
              "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2},
}
OPENAI_BODY: dict[str, Any] = {
    "id": "chatcmpl-1", "object": "chat.completion", "model": "gpt-4o",
    "choices": [{"index": 0, "finish_reason": "length",
                 "message": {"role": "assistant", "content": "hi"}}],
    "usage": {"prompt_tokens": 5, "completion_tokens": 9, "total_tokens": 14,
              "prompt_tokens_details": {"cached_tokens": 4}},
}


def _sse(*events: Any) -> list[bytes]:
    out = []
    for event in events:
        data = event if isinstance(event, str) else json.dumps(event)
        out.append(f"data: {data}\n\n".encode())
    return out


ANTHROPIC_SSE = _sse(
    {"type": "message_start", "message": {
        "type": "message", "model": "claude-haiku-4-5-20251001",
        "usage": {"input_tokens": 11, "output_tokens": 1,
                                     "cache_read_input_tokens": 3}}},
    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}},
    {"type": "message_delta", "delta": {"stop_reason": "max_tokens"},
     "usage": {"output_tokens": 42}},
    {"type": "message_stop"},
)


def _openai_chunk(finish: str | None, usage: dict[str, int] | None = None) -> dict[str, Any]:
    chunk: dict[str, Any] = {
        "object": "chat.completion.chunk",
        "choices": [] if usage else [{"index": 0, "delta": {}, "finish_reason": finish}],
    }
    if usage:
        chunk["usage"] = usage
    return chunk


OPENAI_SSE = _sse(
    _openai_chunk(None), _openai_chunk("tool_calls"),
    _openai_chunk(None, {"prompt_tokens": 6, "completion_tokens": 8}), "[DONE]",
)


@pytest.fixture(autouse=True)
def _clean_hooks() -> Iterator[None]:
    uninstall_all()
    yield
    uninstall_all()


@pytest.fixture
def capsule(tmp_path: Path) -> Iterator[Path]:
    writer = CapsuleWriter("run-wire-usage", tmp_path)
    writer.open()
    token = install_all(writer, "0" * 16)
    try:
        yield writer.capsule_dir
    finally:
        uninstall_all(token)


def _record(capsule: Path) -> dict[str, Any]:
    (line,) = (capsule / "model-calls.jsonl").read_text().splitlines()
    record: dict[str, Any] = json.loads(line)
    jsonschema.validate(record, SCHEMA)
    return record


def _client(response: Any) -> Any:
    return httpx.Client(transport=httpx.MockTransport(lambda request: response))


def _post(url: str, response: Any) -> None:
    with _client(response) as client:
        client.post(url, json={"model": "m", "messages": []})


def _stream(url: str, chunks: list[bytes], *, read: int | None = None) -> bytes:
    response = httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=iter(chunks))
    seen = b""
    with _client(response) as client:
        with client.stream("POST", url, json={"model": "m", "stream": True}) as reply:
            for count, data in enumerate(reply.iter_raw(), 1):
                seen += data
                if count == read:
                    break
    return seen


def test_anthropic_buffered(capsule: Path) -> None:
    _post(ANTHROPIC_URL, httpx.Response(200, json=ANTHROPIC_BODY))
    record = _record(capsule)
    assert record["gen_ai.usage.input_tokens"] == 11
    assert record["gen_ai.usage.output_tokens"] == 7
    assert record["nova.usage"] == {
        "input_tokens": 11, "output_tokens": 7, "cached_tokens": 3, "cache_write_tokens": 2}
    assert record["gen_ai.response.finish_reasons"] == ["stop"]
    assert record["extensions"]["io.novafabric.provider_finish_reasons"] == ["end_turn"]
    # The bytes replay serves are the recorded ones, unchanged.
    chunks = record["extensions"][WIRE_RESPONSE_EXT]["chunks"]
    assert json.loads("".join(chunks)) == ANTHROPIC_BODY


def test_openai_buffered(capsule: Path) -> None:
    _post(OPENAI_URL, httpx.Response(200, json=OPENAI_BODY))
    record = _record(capsule)
    assert record["gen_ai.usage.input_tokens"] == 5
    assert record["gen_ai.usage.output_tokens"] == 9
    assert record["nova.usage"]["cached_tokens"] == 4
    assert record["gen_ai.response.finish_reasons"] == ["length"]


def test_anthropic_stream_is_passed_through_and_decoded(capsule: Path) -> None:
    assert _stream(ANTHROPIC_URL, ANTHROPIC_SSE) == b"".join(ANTHROPIC_SSE)
    record = _record(capsule)
    assert record["gen_ai.usage.input_tokens"] == 11
    assert record["gen_ai.usage.output_tokens"] == 42
    assert record["nova.usage"]["cached_tokens"] == 3
    assert record["gen_ai.response.finish_reasons"] == ["length"]


def test_abandoned_anthropic_stream_has_no_output_count(capsule: Path) -> None:
    """``message_start`` carries a placeholder output count: not the call's."""
    _stream(ANTHROPIC_URL, ANTHROPIC_SSE, read=2)
    record = _record(capsule)
    assert record["gen_ai.usage.input_tokens"] == 11
    assert "gen_ai.usage.output_tokens" not in record
    assert "output_tokens" not in record["nova.usage"]
    assert "gen_ai.response.finish_reasons" not in record


def test_openai_stream(capsule: Path) -> None:
    _stream(OPENAI_URL, OPENAI_SSE)
    record = _record(capsule)
    assert record["gen_ai.usage.input_tokens"] == 6
    assert record["gen_ai.usage.output_tokens"] == 8
    assert record["gen_ai.response.finish_reasons"] == ["tool_calls"]


def test_requests_buffered(capsule: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def send(self: Any, request: Any, **kwargs: Any) -> Any:
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(ANTHROPIC_BODY).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    requests.post(ANTHROPIC_URL, json={"model": "m", "messages": []}, timeout=5)
    record = _record(capsule)
    assert record["gen_ai.usage.output_tokens"] == 7
    assert record["gen_ai.response.finish_reasons"] == ["stop"]


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, {"object": "list", "data": [], "usage": {"prompt_tokens": 3}}),
        (200, ["not", "an", "object"]),
        (429, OPENAI_BODY),
        (200, {"object": "chat.completion", "usage": {"prompt_tokens": "5"},
               "choices": [{"index": 0, "finish_reason": "not_a_known_value"}]}),
    ],
)
def test_nothing_is_invented(status: int, body: Any) -> None:
    record: dict[str, Any] = {"gen_ai.usage.input_tokens": 0, "gen_ai.usage.output_tokens": 0}
    sink = WireBodySink()
    sink.add(json.dumps(body).encode())
    apply_response(record, status=status, reason="", headers=None, sink=sink,
                   streamed=False, complete=True)
    assert record["gen_ai.usage.input_tokens"] == 0
    assert record["gen_ai.usage.output_tokens"] == 0
    assert "nova.usage" not in record
    assert "gen_ai.response.finish_reasons" not in record


@pytest.mark.parametrize(
    ("url", "body"), [(ANTHROPIC_URL, ANTHROPIC_BODY), (OPENAI_URL, OPENAI_BODY)])
def test_buffered_reply_names_the_response_model(
    capsule: Path, url: str, body: dict[str, Any],
) -> None:
    _post(url, httpx.Response(200, json=body))
    record = _record(capsule)
    assert record["gen_ai.request.model"] == "m"
    assert record["gen_ai.response.model"] == body["model"]


def test_anthropic_stream_names_the_response_model(capsule: Path) -> None:
    _stream(ANTHROPIC_URL, ANTHROPIC_SSE)
    assert _record(capsule)["gen_ai.response.model"] == "claude-haiku-4-5-20251001"


def test_openai_stream_names_the_response_model(capsule: Path) -> None:
    """Azure's first chunk carries ``model: ""``: the first non-empty one counts."""
    chunks = [{**_openai_chunk(None), "model": ""},
              {**_openai_chunk("stop"), "model": "gpt-4o-2024-08-06"}]
    _stream(OPENAI_URL, _sse(*chunks, "[DONE]"))
    assert _record(capsule)["gen_ai.response.model"] == "gpt-4o-2024-08-06"


@pytest.mark.parametrize(("status", "model"), [(200, None), (200, ""), (200, 7), (429, "other")])
def test_reply_without_a_usable_model_keeps_the_requested_one(status: int, model: Any) -> None:
    record: dict[str, Any] = {"gen_ai.response.model": "m"}
    sink = WireBodySink()
    sink.add(json.dumps({**OPENAI_BODY, "model": model}).encode())
    apply_response(record, status=status, reason="", headers=None, sink=sink,
                   streamed=False, complete=True)
    assert record["gen_ai.response.model"] == "m"


def _fed(sink: WireBodySink, data: bytes) -> WireBodySink:
    for at in range(0, len(data), 7):
        sink.add(data[at : at + 7])
    sink.close()
    return sink


def test_a_raw_deflate_stream_is_decompressed() -> None:
    packer = zlib.compressobj(wbits=-15)
    sink = _fed(WireBodySink(encoding="deflate"), packer.compress(b"hello") + packer.flush())
    assert (sink.not_recorded, "".join(sink.chunks), sink.truncated) == (None, "hello", False)


def test_a_compressed_body_past_the_cap_is_dropped_without_inflating_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_wire_body, "MAX_WIRE_BODY_CHARS", 1000)
    sink = WireBodySink(encoding="gzip")
    sink.add(gzip.compress(b"x" * 10_000_000))
    assert sink.chunks == []
    assert sink.not_recorded is not None and "-character cap" in sink.not_recorded


@pytest.mark.parametrize(
    "data",
    [b"not gzip at all", gzip.compress(b"a", mtime=0) + b"trailing"],
    ids=["not-gzip", "trailing-bytes"],
)
def test_a_body_that_does_not_decompress_cleanly_is_not_recorded(data: bytes) -> None:
    sink = _fed(WireBodySink(encoding="gzip"), data)
    assert sink.chunks == [] and sink.not_recorded is not None


@pytest.mark.parametrize("encoding", ["br", "zstd", "compress", "gzip, br"])
def test_other_encodings_are_still_not_recorded(encoding: str) -> None:
    assert WireBodySink(encoding=encoding).not_recorded is not None


def test_a_stream_read_to_its_end_inside_the_compressed_data_is_not_recorded() -> None:
    record: dict[str, Any] = {}
    sink = WireBodySink(encoding="gzip")
    sink.add(gzip.compress(b"hello world")[:-4])
    apply_response(record, status=200, reason="", headers=None, sink=sink,
                   streamed=True, complete=True)
    assert WIRE_RESPONSE_EXT not in record["extensions"]


@pytest.mark.parametrize("encoding", ["br", "zstd"])
def test_bytes_the_library_already_decoded_are_recorded_as_they_are(encoding: str) -> None:
    sink = WireBodySink(encoding=encoding, library_decodes=[encoding])
    sink.decoded = True
    sink.add(b"hello")
    assert (sink.not_recorded, sink.chunks) == (None, ["hello"])
    sink.decoded = False  # now the compressed bytes themselves: nothing here inflates them
    sink.add(b"\x00\x01")
    assert sink.chunks == [] and sink.not_recorded is not None


# Cohere's native v2 chat API, shapes as in docs.cohere.com/reference/chat and chat-stream.
COHERE_URL = "https://api.cohere.com/v2/chat"
COHERE_USAGE = {
    "billed_units": {"input_tokens": 5, "output_tokens": 26},
    "tokens": {"input_tokens": 71, "output_tokens": 26},
    "cached_tokens": 4,
}
COHERE_BODY: dict[str, Any] = {
    "id": "c14c80c3", "finish_reason": "MAX_TOKENS",
    "message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}]},
    "usage": COHERE_USAGE,
}
COHERE_NOVA_USAGE = {
    "input_tokens": 71, "output_tokens": 26, "cached_tokens": 4,
    "extra": {"billed_input_tokens": 5, "billed_output_tokens": 26},
}
COHERE_SSE = _sse(
    {"type": "message-start", "id": "29f1", "delta": {"message": {"role": "assistant"}}},
    {"type": "content-delta", "index": 0, "delta": {"message": {"content": {"text": "hi"}}}},
    {"type": "message-end", "delta": {"finish_reason": "COMPLETE", "usage": COHERE_USAGE}},
)


def test_cohere_buffered(capsule: Path) -> None:
    with _client(httpx.Response(200, json=COHERE_BODY)) as client:
        client.post(COHERE_URL, json={
            "model": "command-a-03-2025", "messages": [{"role": "user", "content": "q"}],
            "p": 0.5, "k": 40, "max_tokens": 9, "stop_sequences": ["x"]})
    record = _record(capsule)
    assert record["gen_ai.system"] == "cohere"
    assert record["gen_ai.request.model"] == "command-a-03-2025"
    assert record["gen_ai.request.messages"] == [{"role": "user", "content": "q"}]
    assert record["gen_ai.request.top_p"] == 0.5
    assert record["gen_ai.request.top_k"] == 40
    assert record["gen_ai.request.max_tokens"] == 9
    assert record["gen_ai.request.stop_sequences"] == ["x"]
    assert record["gen_ai.usage.input_tokens"] == 71
    assert record["gen_ai.usage.output_tokens"] == 26
    assert record["nova.usage"] == COHERE_NOVA_USAGE
    assert record["gen_ai.response.finish_reasons"] == ["length"]
    assert record["extensions"]["io.novafabric.provider_finish_reasons"] == ["MAX_TOKENS"]


def test_cohere_stream(capsule: Path) -> None:
    _stream(COHERE_URL, COHERE_SSE)
    record = _record(capsule)
    assert record["nova.usage"] == COHERE_NOVA_USAGE
    assert record["gen_ai.response.finish_reasons"] == ["stop"]


def test_cohere_cut_stream_invents_nothing(capsule: Path) -> None:
    _stream(COHERE_URL, COHERE_SSE, read=2)
    record = _record(capsule)
    assert record["nova.usage"] == {}
    assert "gen_ai.usage.output_tokens" not in record
    assert "gen_ai.response.finish_reasons" not in record


def test_p_and_k_are_cohere_names_only(capsule: Path) -> None:
    with _client(httpx.Response(200, json=OPENAI_BODY)) as client:
        client.post(OPENAI_URL, json={"model": "m", "messages": [], "p": 0.5, "k": 40})
    record = _record(capsule)
    assert "gen_ai.request.top_p" not in record
    assert "gen_ai.request.top_k" not in record
