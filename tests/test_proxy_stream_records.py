"""The record of an answer the proxies relay says what the client saw: a stream cut short,
one that ended in an error, tool calls without an index, and the shapes of SSE and JSON
that were recorded as if no answer had come.
"""
from __future__ import annotations

import gzip
import io
import json
import sys
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy._bounded import Answer, BoundedMessage
from novafabric.proxy.api_proxy import ApiProxy
from novafabric.proxy.mcp_proxy import MCPProxy

RUN_ID = "01TESTPROXYSTREAMRECORDS0000"
REQUEST = b'{"model":"m","messages":[],"stream":true}'
OPENAI = "/v1/chat/completions"
DONE = b"data: [DONE]\n\n"


def _data(payload: Any) -> bytes:
    return b"data: " + json.dumps(payload).encode() + b"\n\n"


def _chunk(delta: dict[str, Any], finish: str | None = None) -> bytes:
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    return _data({"id": "c", "model": "m", "choices": [choice]})


def _tool(name: str, arguments: str, **more: Any) -> dict[str, Any]:
    call = {"type": "function", "function": {"name": name, "arguments": arguments}, **more}
    return {"tool_calls": [call]}


class Sink:
    """A client that keeps what it is sent."""

    def __init__(self) -> None:
        self.body = b""
        self.ended = False

    def start(self, *_: Any) -> None:
        return

    def write(self, data: bytes) -> None:
        self.body += data

    def end(self) -> None:
        self.ended = True


Ask = Callable[..., tuple[Sink, dict[str, Any]]]


@pytest.fixture
def ask(tmp_path: Path) -> Iterator[Ask]:
    """Relay one stream of *body*, which the upstream ends by closing the connection."""
    answer: dict[str, Any] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - stdlib API
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            if answer["encoding"]:
                self.send_header("Content-Encoding", answer["encoding"])
            self.end_headers()
            self.wfile.write(answer["body"])

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    proxy = ApiProxy(
        listen_host="127.0.0.1", listen_port=0, writer=writer, parent_span_id="0" * 16,
        upstream_url=f"http://127.0.0.1:{server.server_address[1]}",
    )

    def relay(
        body: bytes, *, path: str = OPENAI, encoding: str = ""
    ) -> tuple[Sink, dict[str, Any]]:
        answer.update(body=body, encoding=encoding)
        sink = Sink()
        proxy._relay_stream(path, {}, REQUEST, sink)
        text = (tmp_path / RUN_ID / "model-calls.jsonl").read_text()
        [record] = [json.loads(line) for line in text.splitlines()]
        return sink, record

    try:
        yield relay
    finally:
        server.shutdown()
        server.server_close()


# ── A gzip stream ────────────────────────────────────────────────────────────

_LONG = b"".join(_chunk({"content": f"{n * n} "}) for n in range(500)) + DONE


def test_a_gzip_stream_cut_by_a_clean_close_is_not_complete(ask: Ask) -> None:
    sink, record = ask(gzip.compress(_LONG)[:-600], encoding="gzip")

    assert sink.body and _LONG.startswith(sink.body)
    assert not sink.ended
    assert record["status"] == "error"
    assert record["error"]["type"] == "UpstreamError"
    assert record["extensions"]["io.novafabric.stream_complete"] is False
    assert record["gen_ai.response.choices"][0]["message"]["content"].startswith("0 1 4 9 ")


@pytest.mark.parametrize("body", [_LONG, b""], ids=["events", "nothing"])
def test_a_whole_gzip_stream_is_complete(ask: Ask, body: bytes) -> None:
    sink, record = ask(gzip.compress(body) if body else b"", encoding="gzip")

    assert sink.body == body
    assert sink.ended
    assert record["status"] == "success"
    assert "io.novafabric.stream_complete" not in record["extensions"]


# ── An error in the stream ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ({"error": {"message": "overloaded", "code": 529}}, ("529", "overloaded")),
        ({"error": {"message": "slow", "type": "server_error", "code": None}},
         ("server_error", "slow")),
        ({"error": "broken"}, ("error", "broken")),
        ({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
         ("overloaded_error", "Overloaded")),
    ],
)
def test_an_error_event_makes_the_call_an_error(
    ask: Ask, error: dict[str, Any], expected: tuple[str, str]
) -> None:
    sink, record = ask(_chunk({"content": "part"}) + _data(error))

    assert sink.ended
    assert record["status"] == "error"
    assert (record["error"]["type"], record["error"]["message"]) == expected
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "part"


def test_a_null_error_field_is_no_error(ask: Ask) -> None:
    _, record = ask(_data({"id": "c", "error": None, "choices": []}) + DONE)

    assert record["status"] == "success"
    assert "error" not in record


# ── Tool calls without an index ──────────────────────────────────────────────


def _tool_calls(record: dict[str, Any]) -> list[tuple[str, str, Any]]:
    [choice] = record["gen_ai.response.choices"]
    return [(c["id"], c["name"], c["arguments"]) for c in choice["message"]["tool_calls"]]


@pytest.mark.parametrize("index", [{}, {"index": None}], ids=["absent", "null"])
def test_parallel_tool_calls_without_an_index_stay_apart(
    ask: Ask, index: dict[str, Any]
) -> None:
    _, record = ask(
        _chunk(_tool("f", '{"a":', id="1", **index))
        + _chunk({"tool_calls": [{"function": {"arguments": "1}"}, **index}]})
        + _chunk(_tool("g", '{"b":2}', id="2", **index), "tool_calls") + DONE
    )

    assert _tool_calls(record) == [("1", "f", {"a": 1}), ("2", "g", {"b": 2})]


def test_a_repeated_id_without_an_index_is_the_same_tool_call(ask: Ask) -> None:
    more = {"tool_calls": [{"id": "1", "function": {"arguments": "1}"}}]}
    _, record = ask(_chunk(_tool("f", '{"a":', id="1")) + _chunk(more) + DONE)

    assert _tool_calls(record) == [("1", "f", {"a": 1})]


# ── SSE lines that end in CR ─────────────────────────────────────────────────


@pytest.mark.parametrize("newline", [b"\r", b"\r\n"], ids=["CR", "CRLF"])
def test_the_line_ending_does_not_change_the_record(ask: Ask, newline: bytes) -> None:
    body = _chunk({"content": "Hel"}) + _chunk({"content": "lo"}, "stop") + DONE

    _, record = ask(body.replace(b"\n", newline))

    assert record["gen_ai.response.choices"][0]["message"]["content"] == "Hello"
    assert record["extensions"]["io.novafabric.streaming"]["chunk_count"] == 3


@pytest.mark.parametrize("newline", [b"\n", b"\r", b"\r\n"], ids=["LF", "CR", "CRLF"])
@pytest.mark.parametrize("piece", [1, 7, 10_000])
def test_an_mcp_stream_is_read_with_any_line_ending(newline: bytes, piece: int) -> None:
    response = {"jsonrpc": "2.0", "id": 1, "result": {"content": []}}
    body = _data({"jsonrpc": "2.0", "method": "notifications/progress"}) + _data(response)
    body = body.replace(b"\n", newline)
    answer = Answer("text/event-stream", ["1"])

    for start in range(0, len(body), piece):
        answer.feed(body[start:start + piece])

    assert answer.events == 2
    assert answer.response(1) == (response, False)


# ── JSON nested too deep to read ─────────────────────────────────────────────

_DEEP = b'[{"a":"]}",' + b'"b":' + b"[" * 200_000 + b"]" * 200_000 + b"}]"


@pytest.mark.parametrize("side", ["request", "response"])
def test_a_message_nested_too_deep_is_recorded_without_its_content(
    tmp_path: Path, side: str
) -> None:
    arguments, content = (_DEEP, b"[]") if side == "request" else (b"0", _DEEP)
    request = (b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"t",'
               b'"arguments":{"x":' + arguments + b"}}}\n")
    # The id after the deep part, as a server may write it.
    answer = tmp_path / "answer"
    answer.write_bytes(b'{"jsonrpc":"2.0","result":{"content":' + content + b'},"id":1}\n')
    script = (
        "import sys; sys.stdin.buffer.readline(); "
        f"sys.stdout.buffer.write(open({str(answer)!r}, 'rb').read())"
    )
    writer, out = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path), io.BytesIO()
    writer.open()

    MCPProxy(
        upstream_cmd=[sys.executable, "-c", script], writer=writer, parent_span_id="0" * 16,
        client_in=io.BytesIO(request), client_out=out,
    ).run()

    assert out.getvalue() == answer.read_bytes()
    text = (tmp_path / RUN_ID / "tool-calls.jsonl").read_text()
    [record] = [json.loads(line) for line in text.splitlines()]
    assert record["status"] == "success"
    assert record["tool_name"] == "t"
    assert record["extensions"]["io.novafabric.record_truncated"] == side


def test_a_deep_message_that_is_cut_off_is_not_an_answer() -> None:
    message = BoundedMessage()
    message.feed(b'{"id":1,"result":{"content":' + b"[" * 200_000)

    assert message.value()[0] is None
