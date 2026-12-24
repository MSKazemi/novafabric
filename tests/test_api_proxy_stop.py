"""What ``nova api-proxy`` records of the calls that do not end the usual way: the proxy is
stopped while they are open, or a body cannot be read. The record and the client agree.
"""
from __future__ import annotations

import http.client
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy import api_proxy
from novafabric.proxy.api_proxy import ApiProxy

RUN_ID = "01TESTAPIPROXYSTOP0000000000"
PATH = "/v1/chat/completions"
STREAM_REQUEST = b'{"model":"m","messages":[],"stream":true}'
PLAIN_REQUEST = b'{"model":"m","messages":[]}'
ANSWER = b'{"id":"x","choices":[{"index":0,"message":{"role":"assistant","content":"hi"}}]}'

_PROXY = """
import sys
from pathlib import Path
from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.api_proxy import ApiProxy
import threading, time
writer = CapsuleWriter(run_id=sys.argv[2], base_dir=Path(sys.argv[1]))
writer.open()
proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0, upstream_url=sys.argv[3],
                 writer=writer, parent_span_id="0" * 16)
def tell():
    while proxy._server is None:
        time.sleep(0.01)
    print(proxy._server.server_address[1], flush=True)
threading.Thread(target=tell, daemon=True).start()
sys.exit(proxy.run())
"""


def _event(delta: dict[str, Any]) -> bytes:
    payload = {"id": "c", "model": "m", "choices": [{"index": 0, "delta": delta}]}
    return b"data: " + json.dumps(payload).encode() + b"\n\n"


class Upstream:
    """Answers with *answer*; one that stays open waits for ``release``."""

    def __init__(self) -> None:
        self.answer: Callable[[BaseHTTPRequestHandler], None] = self.hold
        self.bodies: list[bytes] = []
        self.asked = threading.Event()
        self.release = threading.Event()
        self.base = ""

    def hold(self, handler: BaseHTTPRequestHandler) -> None:
        self.release.wait(30)

    def stream_and_hold(self, handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()  # HTTP/1.0: the body ends with the connection
        handler.wfile.write(_event({"content": "Hé"}))
        handler.wfile.flush()
        self.release.wait(30)

    def give(self, body: bytes, content_type: str = "application/json") -> None:
        def answer(handler: BaseHTTPRequestHandler) -> None:
            handler.send_response(200)
            handler.send_header("Content-Type", content_type)
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)

        self.answer = answer


@pytest.fixture
def upstream() -> Iterator[Upstream]:
    state = Upstream()

    class Handler(BaseHTTPRequestHandler):
        def _serve(self) -> None:
            state.bodies.append(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            state.asked.set()
            try:
                state.answer(self)
            except OSError:
                pass  # the proxy closed the connection

        do_POST = do_PUT = _serve

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield state
    finally:
        state.release.set()
        server.shutdown()
        server.server_close()


def _proxy(tmp_path: Path, upstream: Upstream) -> ApiProxy:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return ApiProxy(
        listen_host="127.0.0.1", listen_port=0, upstream_url=upstream.base,
        writer=writer, parent_span_id="0" * 16, upstream_timeout_s=30.0,
    )


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    text = (tmp_path / RUN_ID / "model-calls.jsonl").read_text()
    return [json.loads(line) for line in text.splitlines()]


class Sink:
    """A client that keeps what it is sent."""

    def __init__(self) -> None:
        self.status: int | None = None
        self.got: list[bytes] = []
        self.first = threading.Event()
        self.ended = False

    def start(self, status: int, *_: Any) -> None:
        self.status = status

    def write(self, data: bytes) -> None:
        self.got.append(data)
        self.first.set()

    def end(self) -> None:
        self.ended = True


# ── A stop ───────────────────────────────────────────────────────────────────


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
@pytest.mark.parametrize(
    ("signum", "streamed"),
    [(signal.SIGTERM, True), (signal.SIGINT, True), (signal.SIGTERM, False)],
)
def test_a_signal_records_the_open_call(
    tmp_path: Path, upstream: Upstream, signum: signal.Signals, streamed: bool
) -> None:
    if streamed:
        upstream.answer = upstream.stream_and_hold
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    proxy = subprocess.Popen(
        [sys.executable, "-c", _PROXY, str(tmp_path), RUN_ID, upstream.base],
        stdout=subprocess.PIPE, env=env,
    )
    try:
        assert proxy.stdout is not None
        conn = http.client.HTTPConnection("127.0.0.1", int(proxy.stdout.readline()), timeout=20)
        conn.request("POST", PATH, STREAM_REQUEST if streamed else PLAIN_REQUEST)
        if streamed:
            assert conn.getresponse().read1(65536)
        else:
            assert upstream.asked.wait(20)

        proxy.send_signal(signum)

        assert proxy.wait(timeout=20) == 128 + signum
        [record] = _records(tmp_path)
        if streamed:
            assert record["extensions"]["io.novafabric.stream_complete"] is False
            [choice] = record["gen_ai.response.choices"]
            assert choice["message"]["content"] == "Hé"
        else:
            assert record["status"] == "error"
            assert record["error"]["type"] == "NoResponse"
    finally:
        proxy.kill()
        proxy.wait()


@pytest.mark.parametrize("ask_stream", [False, True])
def test_an_answer_that_comes_after_the_stop_is_not_given_to_the_client(
    tmp_path: Path, upstream: Upstream, ask_stream: bool
) -> None:
    def late(handler: BaseHTTPRequestHandler) -> None:
        upstream.release.wait(30)
        upstream.give(ANSWER)
        upstream.answer(handler)

    upstream.answer = late
    proxy, sink = _proxy(tmp_path, upstream), Sink()

    def ask() -> None:
        if ask_stream:
            proxy._relay_stream(PATH, {}, STREAM_REQUEST, sink)
        else:
            status, body, *_ = proxy._handle_request_ex("POST", PATH, {}, PLAIN_REQUEST)
            sink.start(status)
            sink.write(body)

    client = threading.Thread(target=ask, daemon=True)
    client.start()
    assert upstream.asked.wait(20)

    proxy._record_in_flight()
    upstream.release.set()
    client.join(20)

    assert sink.status == 503
    assert b"stopped" in b"".join(sink.got)
    [record] = _records(tmp_path)
    assert record["error"]["type"] == "NoResponse"


def test_a_stream_gets_nothing_more_after_the_stop(tmp_path: Path, upstream: Upstream) -> None:
    def two_events(handler: BaseHTTPRequestHandler) -> None:
        upstream.stream_and_hold(handler)
        handler.wfile.write(_event({"content": "late"}))

    upstream.answer = two_events
    proxy, sink = _proxy(tmp_path, upstream), Sink()
    client = threading.Thread(
        target=proxy._relay_stream, args=(PATH, {}, STREAM_REQUEST, sink), daemon=True
    )
    client.start()
    assert sink.first.wait(20)

    proxy._record_in_flight()
    upstream.release.set()
    client.join(20)

    assert not client.is_alive()
    assert b"".join(sink.got) == _event({"content": "Hé"})
    assert not sink.ended
    [record] = _records(tmp_path)
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "Hé"


def test_nothing_is_forwarded_after_the_stop(tmp_path: Path, upstream: Upstream) -> None:
    proxy, sink = _proxy(tmp_path, upstream), Sink()
    proxy._record_in_flight()

    status, *_ = proxy._handle_request_ex("POST", PATH, {}, PLAIN_REQUEST)
    proxy._relay_stream(PATH, {}, STREAM_REQUEST, sink)

    assert (status, sink.status) == (503, 503)
    assert upstream.bodies == []
    assert _records(tmp_path) == []


def test_a_client_that_takes_no_bytes_does_not_hold_up_the_stop(
    tmp_path: Path, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_proxy, "STOP_DRAIN_SECONDS", 0.05)
    upstream.answer = upstream.stream_and_hold
    blocked, unblock = threading.Event(), threading.Event()

    class Stuck(Sink):
        def write(self, data: bytes) -> None:
            blocked.set()
            unblock.wait(30)

    proxy = _proxy(tmp_path, upstream)
    client = threading.Thread(
        target=proxy._relay_stream, args=(PATH, {}, STREAM_REQUEST, Stuck()), daemon=True
    )
    client.start()
    assert blocked.wait(20)
    try:
        started = time.monotonic()
        proxy._record_in_flight()
        assert time.monotonic() - started < 10  # the write is still blocked
    finally:
        unblock.set()
        upstream.release.set()
        client.join(20)
    [record] = _records(tmp_path)  # one, also after the client's thread went on
    assert record["extensions"]["io.novafabric.stream_complete"] is False


def test_all_open_streams_stop_together(tmp_path: Path, upstream: Upstream) -> None:
    """Writing a record takes time; the other streams must not go on meanwhile."""

    def two_events(handler: BaseHTTPRequestHandler) -> None:
        upstream.stream_and_hold(handler)
        handler.wfile.write(_event({"content": "late"}))

    upstream.answer = two_events
    proxy, sinks = _proxy(tmp_path, upstream), [Sink(), Sink(), Sink()]
    clients = [
        threading.Thread(
            target=proxy._relay_stream, args=(PATH, {}, STREAM_REQUEST, sink), daemon=True
        )
        for sink in sinks
    ]
    for client, sink in zip(clients, sinks, strict=True):
        client.start()
        assert sink.first.wait(20)
    record_call = proxy._record_call

    def slowly(**fields: Any) -> None:
        # Until the other two streams have moved on: ended, or sent the late piece.
        upstream.release.set()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and 2 > sum(
            len(sink.got) > 1 or not client.is_alive()
            for client, sink in zip(clients, sinks, strict=True)
        ):
            time.sleep(0.01)
        record_call(**fields)

    proxy._record_call = slowly  # type: ignore[method-assign]
    proxy._record_in_flight()
    for client in clients:
        client.join(20)

    assert [b"".join(sink.got) for sink in sinks] == [_event({"content": "Hé"})] * 3
    contents = [r["gen_ai.response.choices"][0]["message"]["content"] for r in _records(tmp_path)]
    assert contents == ["Hé"] * 3


def test_a_stop_just_before_the_answer_begins_gives_the_client_an_error(
    tmp_path: Path, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The upstream has answered, the client has nothing yet: both hear of no response."""
    upstream.answer = upstream.stream_and_hold
    proxy, sink = _proxy(tmp_path, upstream), Sink()
    relayed_headers = api_proxy._filter_response_headers

    def stop_first(headers: Any) -> list[tuple[str, str]]:
        proxy._record_in_flight()
        return relayed_headers(headers)

    monkeypatch.setattr(api_proxy, "_filter_response_headers", stop_first)
    proxy._relay_stream(PATH, {}, STREAM_REQUEST, sink)

    assert sink.status == 503
    assert b"stopped" in b"".join(sink.got)
    [record] = _records(tmp_path)
    assert record["error"]["type"] == "NoResponse"


def test_a_stop_while_the_answer_begins_records_a_stream(
    tmp_path: Path, upstream: Upstream
) -> None:
    upstream.answer = upstream.stream_and_hold
    proxy = _proxy(tmp_path, upstream)
    stop = threading.Thread(target=proxy._record_in_flight, daemon=True)

    class Starting(Sink):
        def start(self, status: int, *_: Any) -> None:
            [flight] = proxy._flights.values()
            stop.start()
            deadline = time.monotonic() + 20
            while not flight._claimed.locked() and time.monotonic() < deadline:
                time.sleep(0.01)
            super().start(status)

    sink = Starting()
    proxy._relay_stream(PATH, {}, STREAM_REQUEST, sink)
    stop.join(20)

    assert sink.status == 200
    assert not sink.ended
    [record] = _records(tmp_path)
    assert record["status"] == "success"
    assert record["extensions"]["io.novafabric.stream_complete"] is False


# ── Bodies that cannot be read ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("request_body", "answer"),
    [
        (b'{"model":"m","messages":' + b"[" * 200_000 + b"]" * 200_000 + b"}", ANSWER),
        (PLAIN_REQUEST, b'{"id":"x","content":5}'),
    ],
    ids=["request nested too deep", "content is a number"],
)
def test_the_client_gets_an_answer_the_record_cannot_read(
    tmp_path: Path, upstream: Upstream, request_body: bytes, answer: bytes
) -> None:
    upstream.give(answer)
    proxy = _proxy(tmp_path, upstream)
    assert not api_proxy._asks_for_stream(PATH, request_body)

    status, body, *_ = proxy._handle_request_ex("POST", PATH, {}, request_body)

    assert (status, body) == (200, answer)
    [record] = _records(tmp_path)
    assert record["gen_ai.response.id"] == "x"


def test_a_failure_to_record_a_plain_answer_does_not_cost_the_client_it(
    tmp_path: Path, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream.give(ANSWER)
    proxy = _proxy(tmp_path, upstream)

    def broken(**_: Any) -> None:
        raise TypeError("no record")

    monkeypatch.setattr(proxy, "_record_call", broken)

    status, body, *_ = proxy._handle_request_ex("POST", PATH, {}, PLAIN_REQUEST)

    assert (status, body) == (200, ANSWER)


def test_a_tool_call_without_an_index_does_not_cost_the_answer(
    tmp_path: Path, upstream: Upstream
) -> None:
    call = {"index": None, "id": "i", "function": {"name": "f", "arguments": '{"a":1}'}}
    upstream.give(
        _event({"content": "hello"}) + _event({"tool_calls": [call]}) + b"data: [DONE]\n\n",
        "text/event-stream",
    )
    proxy = _proxy(tmp_path, upstream)

    proxy._handle_request_ex("POST", PATH, {}, STREAM_REQUEST)

    [record] = _records(tmp_path)
    [choice] = record["gen_ai.response.choices"]
    assert choice["message"]["content"] == "hello"
    assert choice["message"]["tool_calls"] == [{"id": "i", "name": "f", "arguments": {"a": 1}}]


def test_a_put_is_forwarded_with_its_body(tmp_path: Path, upstream: Upstream) -> None:
    upstream.give(b"{}")
    proxy = _proxy(tmp_path, upstream)

    proxy._handle_request_ex("PUT", "/v1/files/1", {}, b"content")

    assert upstream.bodies == [b"content"]
