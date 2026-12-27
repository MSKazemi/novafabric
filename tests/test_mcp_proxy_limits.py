"""What ``nova mcp-proxy`` holds for a record is bounded; what it forwards is not.

A message over the cap crosses the proxy byte for byte. Its record keeps the
call's identity and outcome, omits the oversized content and says so, and a
mocked replay refuses it instead of serving an empty result.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.capture._content_policy import resolve_run_content_policy
from novafabric.capture._tool_codec import (
    TRUNCATED_TOOL_REASON,
    unservable_tool_record_reason,
)
from novafabric.capture._tool_content_projection import apply_tool_content_policy
from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy import _bounded
from novafabric.proxy.mcp_proxy import MCPHttpProxy, MCPProxy
from novafabric.replay._contract import not_servable_reason

RUN_ID = "01HXTEST000000000000000000"
LIMIT = 4096
MARK = "io.novafabric.record_truncated"
BIG = "a" * (LIMIT * 40)


@pytest.fixture(autouse=True)
def small_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_bounded, "MAX_RECORDED_MESSAGE_BYTES", LIMIT)


def _writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return writer


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / RUN_ID / "tool-calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _call(arguments: dict[str, Any], rpc_id: Any = 1) -> bytes:
    return json.dumps({
        "jsonrpc": "2.0", "method": "tools/call",
        "params": {"arguments": arguments, "name": "echo"}, "id": rpc_id,
    }).encode()


def _answer(rpc_id: Any = 1, **result: Any) -> bytes:
    # The id last, as some servers write it: it is past the cap in a large answer.
    return json.dumps({
        "jsonrpc": "2.0", "result": {"content": [{"type": "text", "text": BIG}], **result},
        "id": rpc_id,
    }).encode()


# ── stdio ────────────────────────────────────────────────────────────────────


def _stdio(tmp_path: Path, request: bytes, answer: bytes) -> tuple[bytes, bytes]:
    """(what the client got, what the server got)."""
    seen = tmp_path / "seen"
    reply = tmp_path / "reply"
    reply.write_bytes(answer)
    server = (
        "import pathlib, sys\n"
        f"line = sys.stdin.buffer.readline()\n"
        f"pathlib.Path({str(seen)!r}).write_bytes(line)\n"
        f"sys.stdout.buffer.write(pathlib.Path({str(reply)!r}).read_bytes())\n"
    )
    out = io.BytesIO()
    MCPProxy(
        upstream_cmd=[sys.executable, "-c", server], writer=_writer(tmp_path),
        parent_span_id="0" * 16, client_in=io.BytesIO(request), client_out=out,
    ).run()
    return out.getvalue(), seen.read_bytes()


@pytest.mark.parametrize("is_error", [False, True])
def test_stdio_an_oversized_answer_is_forwarded_whole_and_recorded_as_truncated(
    tmp_path: Path, is_error: bool
) -> None:
    request = _call({"x": 1}) + b"\n"
    answer = _answer(isError=is_error) + b"\n"

    got, _ = _stdio(tmp_path, request, answer)

    assert got == answer
    [record] = _records(tmp_path)
    assert record["tool_name"] == "echo"
    assert record["arguments"] == {"x": 1}
    assert record["status"] == ("error" if is_error else "success")
    assert record["result"] is None
    assert record["mcp"]["response_envelope"] == {}
    assert record["extensions"][MARK] == "response"
    assert BIG not in json.dumps(record)
    assert unservable_tool_record_reason(record)


def test_stdio_an_oversized_request_is_forwarded_whole_and_recorded_as_truncated(
    tmp_path: Path,
) -> None:
    request = _call({"text": BIG}) + b"\n"
    answer = b'{"jsonrpc": "2.0", "id": 1, "result": {"content": []}}\n'

    got, sent = _stdio(tmp_path, request, answer)

    assert (got, sent) == (answer, request)
    [record] = _records(tmp_path)
    assert record["tool_name"] == "echo"
    assert record["arguments"] == {}
    assert record["status"] == "success"
    assert record["extensions"][MARK] == "request"
    assert BIG not in json.dumps(record)


def test_stdio_a_message_under_the_cap_is_recorded_unmarked(tmp_path: Path) -> None:
    request = _call({"x": 1}) + b"\n"
    answer = b'{"jsonrpc": "2.0", "id": 1, "result": {"content": []}}\n'

    _stdio(tmp_path, request, answer)

    [record] = _records(tmp_path)
    assert MARK not in record["extensions"]
    assert record["result"] == {"content": []}
    assert unservable_tool_record_reason(record) is None


# ── HTTP ─────────────────────────────────────────────────────────────────────


class _Upstream:
    def __init__(self, body: bytes, content_type: str, piece: int = 1000) -> None:
        self.status_code = 200
        self.headers = {"content-type": content_type}
        self._pieces = [body[i:i + piece] for i in range(0, len(body), piece)]

    def __enter__(self) -> _Upstream:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def iter_bytes(self) -> Any:
        yield from self._pieces


class _Sink:
    def __init__(self) -> None:
        self.data = b""
        self.length: int | None = None
        self.ended = False

    def start(self, status: int, content_type: str | None,
              headers: list[tuple[str, str]], length: int | None) -> None:
        self.length = length

    def write(self, data: bytes) -> None:
        self.data += data

    def end(self) -> None:
        self.ended = True


def _relay(tmp_path: Path, body: bytes, content_type: str) -> _Sink:
    proxy = MCPHttpProxy(
        listen_host="127.0.0.1", listen_port=0, upstream_url="http://upstream.invalid/mcp",
        writer=_writer(tmp_path), parent_span_id="0" * 16,
    )
    sink = _Sink()
    with patch("httpx.Client.stream", return_value=_Upstream(body, content_type)):
        proxy._relay(_call({}), {}, sink)
    return sink


def test_http_an_oversized_json_answer_is_relayed_whole_and_recorded_as_truncated(
    tmp_path: Path,
) -> None:
    body = _answer()

    sink = _relay(tmp_path, body, "application/json")

    assert sink.data == body
    assert sink.ended or sink.length == len(body)
    [record] = _records(tmp_path)
    assert record["status"] == "success"
    assert record["result"] is None
    assert record["extensions"][MARK] == "response"


def _event(body: bytes) -> bytes:
    return b"data: " + body + b"\r\n\r\n"


def test_http_a_long_stream_of_small_events_keeps_the_response(tmp_path: Path) -> None:
    note = json.dumps({"jsonrpc": "2.0", "method": "n", "params": {"v": "x" * 100}}).encode()
    reply = b'{"jsonrpc": "2.0", "id": 1, "result": {"content": []}}'
    body = _event(note) * 200 + _event(reply)

    sink = _relay(tmp_path, body, "text/event-stream")

    assert sink.data == body and sink.ended
    [record] = _records(tmp_path)
    assert record["result"] == {"content": []}
    assert MARK not in record["extensions"]
    assert record["extensions"]["io.novafabric.streaming"]["chunk_count"] == 201


def test_http_an_oversized_stream_event_is_recorded_as_truncated(tmp_path: Path) -> None:
    body = _event(_answer())

    sink = _relay(tmp_path, body, "text/event-stream")

    assert sink.data == body
    [record] = _records(tmp_path)
    assert record["status"] == "success"
    assert record["result"] is None
    assert record["extensions"][MARK] == "response"


def test_an_oversized_batch_answer_marks_each_call(tmp_path: Path) -> None:
    message = _bounded.BoundedMessage()
    body = b"[" + _answer(1) + b"," + json.dumps(
        {"jsonrpc": "2.0", "id": "two", "error": {"code": 1, "message": BIG}}
    ).encode() + b"]"
    for i in range(0, len(body), 7):
        message.feed(body[i:i + 7])

    parsed, truncated = message.value()

    assert truncated
    assert [m["id"] for m in parsed] == [1, "two"]
    assert "result" in parsed[0] and "error" in parsed[1]
    assert len(json.dumps(parsed)) < 500


def test_a_message_cut_off_past_the_cap_is_not_taken_as_an_answer() -> None:
    message = _bounded.BoundedMessage()
    message.feed(_answer()[:-1])

    assert message.value() == (None, True)


def test_a_replay_refuses_a_truncated_record_and_keeps_saying_why(tmp_path: Path) -> None:
    request = _call({"x": 1}) + b"\n"
    _stdio(tmp_path, request, _answer() + b"\n")
    [record] = _records(tmp_path)

    assert not_servable_reason(record) == TRUNCATED_TOOL_REASON
    # A policy that withholds content keeps the mark: it says nothing of the content.
    policy = resolve_run_content_policy(preview=True, level="standard", key_dir=tmp_path / "keys")
    projected, _ = apply_tool_content_policy(record, policy)
    assert projected["extensions"][MARK] == "response"
