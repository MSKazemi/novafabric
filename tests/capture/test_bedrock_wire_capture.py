"""The urllib3 wire hook records AWS Bedrock Converse responses without reading ahead.

Unit level, in-process: a stdlib fake Bedrock server on 127.0.0.1 (never AWS), the
hook installed over a real ``CapsuleWriter``, and real ``urllib3`` / ``boto3`` clients.
The body is pulled only by the client's own read, the record is written when that
read ends, and the SigV4 headers never reach the record.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import threading
import types
from collections.abc import Iterator
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import _urllib3
from novafabric.capture.hooks._aws_eventstream import encode_message
from novafabric.capture.hooks._url_registry import load_url_registry
from novafabric.capture.hooks._urllib3 import Urllib3Hook
from novafabric.capture.media import (
    MEDIA_CAPTURE_ENV,
    MEDIA_MAX_BYTES_ENV,
    collect_media_artifacts,
    iter_media_parts,
    verify_media_blobs,
)

urllib3 = pytest.importorskip("urllib3")

RUN_ID = "01KBEDROCKWIRE000000000000"
REPO = Path(__file__).resolve().parents[2]
_SCHEMA = json.loads((REPO / "src/novafabric/schemas/model-call.schema.json").read_text())
CONVERSE = {
    "output": {"message": {"role": "assistant", "content": [
        {"text": "Hel"}, {"toolUse": {"toolUseId": "t1", "name": "f", "input": {"a": 1}}},
        {"text": "lo"},
    ]}},
    "stopReason": "tool_use", "usage": {"inputTokens": 5, "outputTokens": 2, "totalTokens": 7},
    "metrics": {"latencyMs": 9},
}


def _event(kind: str, payload: dict[str, Any]) -> bytes:
    return encode_message([(":event-type", kind), (":content-type", "application/json"),
                           (":message-type", "event")], json.dumps(payload).encode())


STREAM = b"".join([
    _event("messageStart", {"role": "assistant", "p": "xyz"}),
    _event("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": "Hi "}}),
    _event("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": "there"}}),
    _event("contentBlockStop", {"contentBlockIndex": 0}),
    _event("messageStop", {"stopReason": "max_tokens"}),
    _event("metadata", {"usage": {"inputTokens": 3, "outputTokens": 4, "totalTokens": 7},
                        "metrics": {"latencyMs": 1}}),
])
EXCEPTION_STREAM = _event("messageStart", {"role": "assistant"}) + encode_message(
    [(":exception-type", "modelStreamErrorException"), (":content-type", "application/json"),
     (":message-type", "exception")],
    json.dumps({"message": "the model failed", "originalStatusCode": 500}).encode(),
)
REASONING_STREAM = b"".join([
    _event("messageStart", {"role": "assistant"}),
    _event("contentBlockDelta", {"contentBlockIndex": 0, "delta": {
        "reasoningContent": {"text": "thinking"}}}),
    _event("contentBlockStop", {"contentBlockIndex": 0}),
    _event("contentBlockDelta", {"contentBlockIndex": 1, "delta": {"text": "ok"}}),
    encode_message([(":event-type", "futureEvent"), (":message-type", "event")], b"not json"),
    _event("messageStop", {"stopReason": "end_turn"}),
])
SEEN: list[dict[str, str]] = []


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802 -- http.server API
        self.rfile.read(int(self.headers.get("content-length", 0)))
        SEEN.append({k.lower(): v for k, v in self.headers.items()})
        status = 200
        if "converse-stream" in self.path:
            data, ctype = STREAM, "application/vnd.amazon.eventstream"
            if "exception" in self.path:
                data = EXCEPTION_STREAM
            elif "reasoning" in self.path:
                data = REASONING_STREAM
        else:
            data, ctype = json.dumps(CONVERSE).encode(), "application/json"
        extra = []
        if "throttle" in self.path:
            status, data = 429, b'{"message":"Too many requests"}'
            extra.append(("x-amzn-ErrorType", "ThrottlingException:http://internal/"))
        if "gzip" in self.path:
            data = gzip.compress(data)
            extra.append(("content-encoding", "gzip"))
        self.send_response(status)
        self.send_header("content-type", ctype)
        self.send_header("x-amzn-RequestId", "rid-1")
        for k, v in extra:
            self.send_header(k, v)
        if "chunked" in self.path:
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            for at in range(0, len(data), 50):
                piece = data[at:at + 50]
                self.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            return
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture(scope="module")
def base() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()


@pytest.fixture
def hook(
    tmp_path: Path, base: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Urllib3Hook]:
    monkeypatch.setenv("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", base)
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    h = Urllib3Hook(writer=writer, parent_span_id="0" * 16)
    h.install()
    try:
        yield h
    finally:
        h.uninstall()


def _validate(record: dict[str, Any]) -> None:
    """The whole record against the in-force schema, Bedrock content blocks included."""
    jsonschema.validate(record, _SCHEMA)


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / RUN_ID / "model-calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _post(base: str, path: str, **kwargs: Any) -> Any:
    pool = urllib3.PoolManager()
    body = json.dumps({"messages": [{"role": "user", "content": [{"text": "q"}]}],
                       "inferenceConfig": {"maxTokens": 8}}).encode()
    return pool.request("POST", base + path, body=body,
                        headers={"Authorization": "AWS4-HMAC-SHA256 Credential=AKIDSECRET/x",
                                 "X-Amz-Date": "20261120T000000Z"}, **kwargs)


def test_the_endpoint_variable_classifies_the_host_at_call_time(
    base: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = load_url_registry()
    url = base + "/model/m/converse"
    monkeypatch.delenv("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL_BEDROCK", raising=False)
    assert registry.gen_ai_system(url) == "unknown"
    monkeypatch.setenv("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", base + "/")
    assert registry.gen_ai_system(url) == "aws.bedrock"
    # Exactly that host:port -- not another port on the same host.
    assert registry.gen_ai_system("http://127.0.0.1:1/model/m/converse") == "unknown"
    assert registry.gen_ai_system(
        "https://bedrock-runtime.eu-central-1.amazonaws.com/model/m/converse"
    ) == "aws.bedrock"


def test_an_unread_body_is_not_read_ahead_and_is_recorded_when_read(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/qwen.qwen3-32b-v1%3A0/converse", preload_content=False)
    assert _records(tmp_path) == [], "recorded before the client read the body"
    assert type(response).read is not urllib3.HTTPResponse.read, "reads are not copied"
    data = b"".join(response.stream(7))
    assert json.loads(data) == CONVERSE
    (record,) = _records(tmp_path)
    assert record["gen_ai.request.model"] == "qwen.qwen3-32b-v1:0"
    assert record["gen_ai.request.max_tokens"] == 8
    (choice,) = record["gen_ai.response.choices"]
    assert choice == {"index": 0, "finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": "Hello",
        "tool_calls": [{"id": "t1", "name": "f", "arguments": {"a": 1}}]}}
    assert record["extensions"]["io.novafabric.bedrock.blocks"] == [
        {"type": "text", "chars": 3}, {"type": "toolUse", "call": 0},
        {"type": "text", "chars": 2},
    ]
    assert record["extensions"]["io.novafabric.provider_finish_reasons"] == ["tool_use"]
    assert ["x-amzn-RequestId", "rid-1"] in record["extensions"][
        "io.novafabric.bedrock.response_headers"]
    text = json.dumps(record)
    assert "AKIDSECRET" not in text and "20261120T000000Z" not in text
    assert "authorization" in SEEN[-1], "the request was sent without its header"
    _validate(record)


def test_a_preloaded_body_is_recorded_at_once(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/m/converse")
    assert json.loads(response.data) == CONVERSE
    (record,) = _records(tmp_path)
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "Hello"


def test_a_stream_is_folded_frame_by_frame(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/m/converse-stream", preload_content=False)
    assert b"".join(response.stream(5)) == STREAM
    (record,) = _records(tmp_path)
    (choice,) = record["gen_ai.response.choices"]
    assert choice["message"] == {"role": "assistant", "content": "Hi there"}
    assert choice["finish_reason"] == "length"
    assert record["gen_ai.usage.output_tokens"] == 4
    assert record["nova.streaming"]["chunk_count"] == 6
    events = record["extensions"]["io.novafabric.bedrock.events"]
    assert events[:3] == [["messageStart", {"role": "assistant"}],
                          ["delta", 0, "text", 3], ["delta", 0, "text", 5]]
    assert "xyz" not in json.dumps(record), "the padding field was recorded"
    _validate(record)


def test_first_token_ms_runs_from_the_request_to_the_first_body_bytes_read(
    hook: Urllib3Hook, base: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pins the Bedrock boundary, which differs from the SDK hooks' one
    (``test_stream_timing_boundaries.py``): the origin is the request itself."""
    now = [Fraction(0)]
    monkeypatch.setattr(_urllib3, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
    make_request = urllib3.HTTPConnectionPool._make_request

    def headers_after_100_ms(*args: Any, **kwargs: Any) -> Any:
        response = make_request(*args, **kwargs)
        now[0] = Fraction(100, 1000)
        return response

    monkeypatch.setattr(urllib3.HTTPConnectionPool, "_make_request", headers_after_100_ms)
    response = _post(base, "/model/m/converse-stream", preload_content=False)
    now[0] = Fraction(250, 1000)
    assert b"".join(response.stream(5)) == STREAM
    (record,) = _records(tmp_path)
    # The first five bytes are part of the messageStart frame: no output yet.
    assert record["nova.streaming"]["first_token_ms"] == 250


def test_a_stream_closed_early_is_flagged_incomplete(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/m/converse-stream", preload_content=False)
    next(response.stream(20))
    response.close()
    (record,) = _records(tmp_path)
    assert record["extensions"]["io.novafabric.stream_complete"] is False


def test_a_json_body_closed_unread_is_recorded_without_a_response(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/m/converse", preload_content=False)
    response.close()
    (record,) = _records(tmp_path)
    assert record["gen_ai.response.choices"] == []
    assert record["extensions"]["io.novafabric.response_not_recorded"] == (
        "the response body was not read to its end"
    )


def test_a_compressed_body_is_not_recorded_but_passes_through(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/m/converse?gzip", preload_content=False)
    assert json.loads(gzip.decompress(b"".join(response.stream(decode_content=False)))) == (
        CONVERSE
    )
    (record,) = _records(tmp_path)
    assert record["gen_ai.response.choices"] == []
    assert "content-encoding" in record["extensions"]["io.novafabric.response_not_recorded"]


def test_boto3_converse_is_recorded_once_with_its_response(
    hook: Urllib3Hook, base: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    boto3 = pytest.importorskip("boto3")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake")
    client = boto3.client("bedrock-runtime", region_name="eu-central-1")
    result = client.converse(modelId="qwen.qwen3-32b-v1:0",
                             messages=[{"role": "user", "content": [{"text": "q"}]}])
    assert result["output"] == CONVERSE["output"]
    stream = client.converse_stream(modelId="m",
                                    messages=[{"role": "user", "content": [{"text": "q"}]}])
    events = list(stream["stream"])
    assert events[1] == {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Hi "}}}
    first, second = _records(tmp_path)
    assert first["gen_ai.request.model"] == "qwen.qwen3-32b-v1:0"
    assert first["gen_ai.response.choices"][0]["message"]["tool_calls"][0]["id"] == "t1"
    assert second["gen_ai.response.choices"][0]["message"]["content"] == "Hi there"
    assert SEEN[-1]["authorization"].startswith("AWS4-HMAC-SHA256")
    assert "AKIDEXAMPLE" not in json.dumps([first, second])


def test_a_record_after_the_hook_is_gone_is_dropped(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/m/converse-stream", preload_content=False)
    hook.uninstall()
    b"".join(response.stream())
    assert _records(tmp_path) == []


def test_a_chunked_stream_is_copied_through_read_chunked(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/m/converse-stream?chunked", preload_content=False)
    assert response.chunked
    assert b"".join(response.stream(16)) == STREAM
    (record,) = _records(tmp_path)
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "Hi there"
    assert "io.novafabric.stream_complete" not in record["extensions"]


def test_a_body_read_with_read1_is_recorded(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/m/converse", preload_content=False)
    parts = []
    while chunk := response.read1(11):
        parts.append(chunk)
    assert json.loads(b"".join(parts)) == CONVERSE
    (record,) = _records(tmp_path)
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "Hello"


def test_an_http_error_records_its_body_and_holds_its_position(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/m/converse?throttle", preload_content=False)
    assert response.status == 429 and response.read() == b'{"message":"Too many requests"}'
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["type"] == "ThrottlingException"
    assert record["error"]["message"] == "Too many requests"
    assert record["extensions"]["io.novafabric.bedrock.http_error"] == {
        "status": 429, "body": '{"message":"Too many requests"}'}
    _validate(record)


def test_a_request_that_raises_holds_its_position_without_a_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    with socket.socket() as probe:  # a free port nothing listens on
        probe.bind(("127.0.0.1", 0))
        dead = f"http://127.0.0.1:{probe.getsockname()[1]}"
    monkeypatch.setenv("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", dead)
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    h = Urllib3Hook(writer=writer, parent_span_id="0" * 16)
    h.install()
    try:
        with pytest.raises(urllib3.exceptions.HTTPError):
            urllib3.PoolManager(retries=False).request("POST", dead + "/model/m/converse",
                                                       body=b"{}")
    finally:
        h.uninstall()
    (record,) = _records(tmp_path)
    assert record["status"] == "error" and record["error"]["type"]
    assert record["extensions"]["io.novafabric.api_surface"] == "aws.bedrock.converse"
    assert record["gen_ai.response.choices"] == []


def test_an_in_stream_exception_is_recorded_as_delivered(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/m/converse-stream?exception", preload_content=False)
    assert b"".join(response.stream()) == EXCEPTION_STREAM
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"] == {"type": "modelStreamErrorException",
                               "message": "the model failed", "traceback_ref": None}
    assert record["extensions"]["io.novafabric.bedrock.events"][-1][0] == "exception"


def test_blocks_the_canonical_message_cannot_hold_are_kept_verbatim(
    hook: Urllib3Hook, base: str, tmp_path: Path
) -> None:
    response = _post(base, "/model/m/converse-stream?reasoning", preload_content=False)
    b"".join(response.stream())
    (record,) = _records(tmp_path)
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "ok"
    events = record["extensions"]["io.novafabric.bedrock.events"]
    assert ["contentBlockDelta", {"contentBlockIndex": 0, "delta": {
        "reasoningContent": {"text": "thinking"}}}] in events
    assert ["raw", {":event-type": "futureEvent", ":message-type": "event"}, "not json"] in events
    assert record["extensions"]["io.novafabric.bedrock.blocks"] == [
        {"type": "other", "index": 0}, {"type": "text", "chars": 2, "index": 1}]


def test_request_extras_are_kept_as_digests_whatever_their_size() -> None:
    from novafabric.capture.hooks._bedrock import MAX_VERBATIM_BYTES, request_extension

    big = request_extension({"system": [{"text": "x" * (MAX_VERBATIM_BYTES + 1)}]})
    assert big is not None
    assert len(big["digests"]["system"]) == 64
    assert "xxxx" not in str(big)
    assert request_extension({"messages": []}) is None


# ── inline media in a Converse request (ADR-0125) ────────────────────────────

#: ``(kind, format, media_type, bytes)`` of each inline block of :data:`MEDIA_REQUEST`.
INLINE = [
    ("image", "png", "image/png", b"\x89PNG-message-image"),
    ("document", "csv", "text/csv", b"name,value\nmessage,1"),
    ("video", "three_gp", "video/3gpp", b"message-video-bytes"),
    ("audio", "mp3", "audio/mpeg", b"message-audio-bytes"),
    ("image", "jpeg", "image/jpeg", b"guard-content-image"),
    ("image", "webp", "image/webp", b"tool-result-image"),
    ("document", "not-a-format", "application/octet-stream", b"tool-result-document"),
]


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _block(at: int, **extra: Any) -> dict[str, Any]:
    kind, fmt, _media_type, raw = INLINE[at]
    return {kind: {"format": fmt, "source": {"bytes": _b64(raw)}, **extra}}


MEDIA_REQUEST: list[dict[str, Any]] = [
    {"role": "user", "content": [
        {"text": "look"}, _block(0), _block(1, name="report", context="the numbers"),
        _block(2), _block(3), {"guardContent": _block(4)},
        {"image": {"format": "png", "source": {"s3Location": {"uri": "s3://b/k.png"}}}},
    ]},
    {"role": "assistant", "content": [
        {"toolUse": {"toolUseId": "t1", "name": "f", "input": {}}},
    ]},
    {"role": "user", "content": [{"toolResult": {
        "toolUseId": "t1", "status": "success",
        "content": [{"text": "see"}, _block(5), _block(6, name="out")],
    }}]},
]


def _post_media(base: str) -> None:
    urllib3.PoolManager().request(
        "POST", base + "/model/m/converse",
        body=json.dumps({"messages": MEDIA_REQUEST}).encode(),
    )


@pytest.mark.parametrize("stored", [False, True])
def test_inline_converse_media_is_recorded_as_references(
    tmp_path: Path, base: str, monkeypatch: pytest.MonkeyPatch, stored: bool
) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", base)
    if stored:
        monkeypatch.setenv(MEDIA_CAPTURE_ENV, "1")
    else:
        monkeypatch.delenv(MEDIA_CAPTURE_ENV, raising=False)
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    h = Urllib3Hook(writer=writer, parent_span_id="0" * 16)
    h.install()
    try:
        _post_media(base)
    finally:
        h.uninstall()

    (record,) = _records(tmp_path)
    text = json.dumps(record)
    for *_rest, raw in INLINE:
        assert _b64(raw) not in text
    _validate(record)

    capsule = tmp_path / RUN_ID
    parts = [media for _, media in iter_media_parts(capsule)]
    assert [(m["type"], m["media_type"], m["content_hash"], m["byte_size"]) for m in parts] == [
        (kind, media_type, "sha256:" + hashlib.sha256(raw).hexdigest(), len(raw))
        for kind, _fmt, media_type, raw in INLINE
    ]
    if stored:
        assert [(capsule / m["blob_ref"]).read_bytes() for m in parts] == [i[3] for i in INLINE]
        assert len(collect_media_artifacts(capsule)) == len(INLINE)
    else:
        assert [m["blob_ref"] for m in parts] == [None] * len(INLINE)
        assert not list(capsule.glob("outputs/*"))
    assert verify_media_blobs(capsule) == []

    user, assistant, tool = record["gen_ai.request.messages"]
    assert user["content"][0] == {"text": "look"}
    # What a document block says beside its bytes stays.
    assert user["content"][2]["name"] == "report"
    assert user["content"][2]["context"] == "the numbers"
    # A guardrail marker stays around its image; a location is not inline content.
    assert user["content"][5]["guardContent"]["type"] == "image"
    assert user["content"][6] == MEDIA_REQUEST[0]["content"][6]
    assert assistant == MEDIA_REQUEST[1]
    result = tool["content"][0]["toolResult"]
    assert (result["toolUseId"], result["status"]) == ("t1", "success")
    assert result["content"][0] == {"text": "see"}


def test_converse_media_above_the_cap_is_a_reference_without_bytes(
    hook: Urllib3Hook, base: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(MEDIA_MAX_BYTES_ENV, "4")
    _post_media(base)
    (record,) = _records(tmp_path)
    assert all(_b64(raw) not in json.dumps(record) for *_rest, raw in INLINE)
    assert [m["blob_ref"] for _, m in iter_media_parts(tmp_path / RUN_ID)] == (
        [None] * len(INLINE)
    )


def test_a_long_exception_text_is_redacted_before_it_is_cut() -> None:
    from novafabric.capture.hooks._bedrock import (
        BEDROCK_CONVERSE_STREAM_SURFACE,
        Folded,
        apply_response,
    )

    start = "postgres://app:" + "pw" * 12
    # Not JSON; the 1024th character is the last one of the password.
    payload = "x" * (1023 - len(start)) + " " + start + "@db.internal/prod"
    record: dict[str, Any] = {}
    folded = Folded(exception={"headers": {":exception-type": "e"}, "payload": payload})
    apply_response(record, BEDROCK_CONVERSE_STREAM_SURFACE, folded)

    assert len(record["error"]["message"]) <= 1024
    assert "pwpw" not in record["error"]["message"]
