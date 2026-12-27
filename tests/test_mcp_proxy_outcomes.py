"""``nova mcp-proxy`` records the real outcome of each ``tools/call``.

Three ways it did not: a server request reusing the call's id was taken for its
response (stdio), a call the server never answered left no record (stdio), and an
HTTP error whose JSON body is not JSON-RPC was recorded as a success.
"""
from __future__ import annotations

import io
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import jsonschema
import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.mcp_proxy import MCPHttpProxy, MCPProxy

RUN_ID = "01HXTEST000000000000000000"
SCHEMA = json.loads(
    (Path(__file__).parents[1] / "src/novafabric/schemas/tool-call.schema.json").read_text()
)
CALL: dict[str, Any] = {
    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
    "params": {"name": "echo", "arguments": {}},
}


def _writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return writer


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    text = (tmp_path / RUN_ID / "tool-calls.jsonl").read_text()
    return [json.loads(line) for line in text.splitlines() if line]


def _run_stdio(tmp_path: Path, script: str, client_in: Any) -> list[dict[str, Any]]:
    MCPProxy(
        upstream_cmd=[sys.executable, "-c", script],
        writer=_writer(tmp_path),
        parent_span_id="0" * 16,
        client_in=client_in,
        client_out=io.BytesIO(),
    ).run()
    return _records(tmp_path)


def _line(msg: dict[str, Any]) -> bytes:
    return (json.dumps(msg) + "\n").encode()


def test_a_server_request_with_the_same_id_is_not_the_response(tmp_path: Path) -> None:
    script = r"""
import json, sys
call = json.loads(sys.stdin.readline())
for msg in (
    {"jsonrpc": "2.0", "id": call["id"], "method": "sampling/createMessage", "params": {}},
    {"jsonrpc": "2.0", "id": call["id"], "error": {"code": -32000, "message": "boom"}},
):
    print(json.dumps(msg), flush=True)
"""
    [record] = _run_stdio(tmp_path, script, io.BytesIO(_line(CALL)))
    assert record["status"] == "error"
    assert record["error"]["message"] == "boom"


def test_a_call_the_server_never_answered_is_recorded(tmp_path: Path) -> None:
    script = "import sys; sys.stdin.readline()"
    [record] = _run_stdio(tmp_path, script, io.BytesIO(_line(CALL)))
    assert record["tool_name"] == "echo"
    assert record["status"] == "error"
    assert record["error"]["type"] == "NoResponse"
    assert record["mcp"]["response_envelope"] == {}
    jsonschema.validate(record, SCHEMA)


def test_a_call_is_pending_before_the_server_can_answer_it(tmp_path: Path) -> None:
    """A server that answers during the proxy's own write must still be paired."""
    proxy = MCPProxy(
        upstream_cmd=["unused"], writer=_writer(tmp_path), parent_span_id="0" * 16,
        client_in=io.BytesIO(_line(CALL)), client_out=io.BytesIO(),
    )

    class _InstantServer(io.BytesIO):
        def flush(self) -> None:
            proxy._inspect_server_message(_line({"jsonrpc": "2.0", "id": 1, "result": {}}))

    proxy._pump_client_to_server(_InstantServer())
    [record] = _records(tmp_path)
    assert record["status"] == "success"


_ANSWER_ONCE = r"""
import json, sys
call = json.loads(sys.stdin.readline())
print(json.dumps({"jsonrpc": "2.0", "id": call["id"], "result": {}}), flush=True)
"""


def test_a_slow_record_write_is_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under load the last write can outlast the server by seconds."""
    append = CapsuleWriter.append_tool_call

    def slow(self: CapsuleWriter, record: Any) -> None:
        time.sleep(2.0)
        append(self, record)

    monkeypatch.setattr(CapsuleWriter, "append_tool_call", slow)
    [record] = _run_stdio(tmp_path, _ANSWER_ONCE, io.BytesIO(_line(CALL)))
    assert record["status"] == "success"


def test_an_answer_still_being_forwarded_is_not_marked_unanswered(tmp_path: Path) -> None:
    class _SlowClient(io.BytesIO):
        def write(self, data: Any) -> int:
            time.sleep(2.0)
            return super().write(data)

    MCPProxy(
        upstream_cmd=[sys.executable, "-c", _ANSWER_ONCE], writer=_writer(tmp_path),
        parent_span_id="0" * 16, client_in=io.BytesIO(_line(CALL)), client_out=_SlowClient(),
    ).run()
    [record] = _records(tmp_path)
    assert record["status"] == "success"


def test_an_answer_the_client_could_not_take_is_still_recorded(tmp_path: Path) -> None:
    class _GoneClient(io.BytesIO):
        def write(self, data: Any) -> int:
            raise BrokenPipeError

    MCPProxy(
        upstream_cmd=[sys.executable, "-c", _ANSWER_ONCE], writer=_writer(tmp_path),
        parent_span_id="0" * 16, client_in=io.BytesIO(_line(CALL)), client_out=_GoneClient(),
    ).run()
    [record] = _records(tmp_path)
    assert record["status"] == "success"


def test_a_pump_still_busy_after_the_wait_is_noted_and_marks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release, finished = threading.Event(), threading.Event()
    noted: list[BaseException] = []
    monkeypatch.setattr("novafabric.proxy.mcp_proxy._DRAIN_SECONDS", 0.5, raising=False)
    monkeypatch.setattr(
        "novafabric.proxy.mcp_proxy.note_capture_failure",
        lambda hook, stream, exc: noted.append(exc),
    )

    class _StuckClient(io.BytesIO):
        def write(self, data: Any) -> int:
            release.wait(30)
            try:
                return super().write(data)
            finally:
                finished.set()

    MCPProxy(
        upstream_cmd=[sys.executable, "-c", _ANSWER_ONCE], writer=_writer(tmp_path),
        parent_span_id="0" * 16, client_in=io.BytesIO(_line(CALL)), client_out=_StuckClient(),
    ).run()
    try:
        written = (tmp_path / RUN_ID / "tool-calls.jsonl").read_text()
        assert written == ""
        assert [type(exc) for exc in noted] == [TimeoutError]
    finally:
        release.set()
        finished.wait(30)


def test_a_pipe_left_open_by_a_child_still_records_the_unanswered_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server exits unanswered while its child keeps stdout open: the pump is
    idle, not behind, so the call is still unanswered."""
    monkeypatch.setattr("novafabric.proxy.mcp_proxy._DRAIN_SECONDS", 0.5, raising=False)
    script = r"""
import subprocess, sys
sys.stdin.readline()
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
"""
    [record] = _run_stdio(tmp_path, script, io.BytesIO(_line(CALL)))
    assert record["error"]["type"] == "NoResponse"


class _Sink:
    def start(self, *args: Any) -> None: ...
    def write(self, data: bytes) -> None: ...
    def end(self) -> None: ...


@pytest.mark.parametrize(
    ("status", "body", "error_type"),
    [
        (401, b'{"detail": "Unauthorized"}', "HttpError"),
        (500, b'{"message": "internal error"}', "HttpError"),
        (200, b"<html>login</html>", "NoResponse"),
    ],
)
def test_an_http_answer_without_a_response_is_not_a_success(
    tmp_path: Path, status: int, body: bytes, error_type: str
) -> None:
    proxy = MCPHttpProxy(
        listen_host="127.0.0.1", listen_port=0, upstream_url="http://upstream.invalid/mcp",
        writer=_writer(tmp_path), parent_span_id="0" * 16,
    )
    response = httpx.Response(status, content=body, headers={"content-type": "application/json"})

    class _Stream:
        def __enter__(self) -> httpx.Response:
            return response

        def __exit__(self, *exc: object) -> None: ...

    with patch("httpx.Client.stream", return_value=_Stream()):
        proxy._relay(json.dumps(CALL).encode(), {}, _Sink())
    [record] = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["type"] == error_type
    jsonschema.validate(record, SCHEMA)


@pytest.mark.parametrize("error", ["boom", ["boom"]], ids=["string", "list"])
def test_an_error_that_is_not_an_object_is_still_recorded(tmp_path: Path, error: Any) -> None:
    proxy = MCPProxy(
        upstream_cmd=["unused"], writer=_writer(tmp_path), parent_span_id="0" * 16,
        client_in=io.BytesIO(), client_out=io.BytesIO(),
    )
    proxy._inspect_client_message(_line(CALL))
    proxy._inspect_server_message(_line({"jsonrpc": "2.0", "id": 1, "error": error}))
    [record] = _records(tmp_path)
    assert record["status"] == "error"
    assert "boom" in record["error"]["message"]
    jsonschema.validate(record, SCHEMA)


@pytest.mark.parametrize(
    "arguments",
    ["9" * 5000, "[" * 100_000 + "]" * 100_000],
    ids=["huge-integer", "deep"],
)
def test_http_forwards_a_request_it_cannot_parse(tmp_path: Path, arguments: str) -> None:
    body = (
        '{"jsonrpc":"2.0","id":1,"method":"tools/call",'
        '"params":{"name":"echo","arguments":{"a":%s}}}' % arguments
    ).encode()
    proxy = MCPHttpProxy(
        listen_host="127.0.0.1", listen_port=1, upstream_url="http://upstream.invalid/",
        writer=_writer(tmp_path), parent_span_id="0" * 16,
    )
    answer = httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}})
    with (
        patch("httpx.post", return_value=answer) as post,
        patch("novafabric.proxy.mcp_proxy.note_capture_failure") as noted,
    ):
        status, _body, _type = proxy.serve_one_request_for_test(body)
    assert status == 200
    assert post.call_args.kwargs["content"] == body
    noted.assert_called_once()


def test_http_notes_a_record_it_could_not_write(tmp_path: Path) -> None:
    writer = _writer(tmp_path)
    proxy = MCPHttpProxy(
        listen_host="127.0.0.1", listen_port=1, upstream_url="http://upstream.invalid/",
        writer=writer, parent_span_id="0" * 16,
    )
    answer = httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}})
    with (
        patch("httpx.post", return_value=answer),
        patch.object(writer, "append_tool_call", side_effect=OSError("disk full")),
        patch("novafabric.proxy.mcp_proxy.note_capture_failure") as noted,
    ):
        status, _body, _type = proxy.serve_one_request_for_test(_line(CALL))
    assert status == 200
    noted.assert_called_once()


@pytest.mark.parametrize("failing", [True, False])
def test_an_elicitation_record_that_cannot_be_written_is_counted(
    tmp_path: Path, failing: bool
) -> None:
    writer = _writer(tmp_path)
    proxy = MCPProxy(
        upstream_cmd=["unused"], writer=writer, parent_span_id="0" * 16,
        client_in=io.BytesIO(), client_out=io.BytesIO(),
    )
    leg = {"jsonrpc": "2.0", "id": 1, "method": "elicitation/inputResponses", "params": {}}
    error = OSError(28, "No space left on device") if failing else None
    with (
        patch.object(writer, "append_tool_call", side_effect=error),
        patch("novafabric.proxy.mcp_proxy.note_capture_failure") as noted,
    ):
        proxy._inspect_client_message(_line(leg))
    assert [c.args[:2] for c in noted.call_args_list] == (
        [("mcp-proxy", "tool-calls")] if failing else []
    )


def test_an_answer_with_invalid_utf8_is_the_calls_answer(tmp_path: Path) -> None:
    answer = b'{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"a\xff"}]}}\n'
    script = f"import sys; sys.stdin.readline(); sys.stdout.buffer.write({answer!r})"

    [record] = _run_stdio(tmp_path, script, io.BytesIO(_line(CALL)))

    assert record["status"] == "success"
    assert record["result"]["content"][0]["text"] == "a\ufffd"


def test_a_large_answer_is_not_read_byte_by_byte(tmp_path: Path) -> None:
    class Pipe(io.RawIOBase):
        reads = 0
        left = io.BytesIO(b"x" * 1_000_000 + b"\n")

        def readable(self) -> bool:
            return True

        def readinto(self, buffer: Any) -> int:
            self.reads += 1
            return self.left.readinto(buffer)

    pipe, out = Pipe(), io.BytesIO()
    proxy = MCPProxy(
        upstream_cmd=["unused"], writer=_writer(tmp_path), parent_span_id="0" * 16,
        client_in=io.BytesIO(), client_out=out,
    )

    proxy._pump_server_to_client(pipe)

    assert len(out.getvalue()) == 1_000_001
    assert pipe.reads < 1000
