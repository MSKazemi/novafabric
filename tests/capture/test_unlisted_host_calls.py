"""A model call to a host the URL registry does not list is counted, never recorded.

The host is a loopback server the registry says nothing about, as a self-hosted model
server or a gateway is. Nothing of the call may reach the capsule but the count.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import EventRecorder, set_current_recorder
from novafabric.capture.hooks._aiohttp import AiohttpHook
from novafabric.capture.hooks._httpx import Httpx2Hook, HttpxHook
from novafabric.capture.hooks._requests import RequestsHook
from novafabric.capture.hooks._unlisted_host import note_unlisted_model_call
from novafabric.capture.hooks._url_registry import UrlRegistry
from novafabric.capture.hooks._urllib import UrllibHook
from novafabric.capture.hooks._urllib3 import Urllib3Hook
from novafabric.capture.record_roles import sdk_call_scope
from novafabric.cli.main import app
from novafabric.evidence.completeness import compute_completeness, compute_coverage

MODEL = {"model": "m", "messages": [{"role": "user", "content": "PRIVATE-PROMPT"}]}
COUNTED = {"model-calls.jsonl": 1}


class _Handler(BaseHTTPRequestHandler):
    """Answers; ``/moved/...`` redirects (307, so the POST is repeated) and ``/busy/...``
    fails once with a 503."""

    failed: set[str] = set()

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers.get("content-length", 0)))
        if self.path.startswith("/moved"):
            self.send_response(307)
            self.send_header("location", self.path.removeprefix("/moved"))
            self.send_header("content-length", "0")
            self.end_headers()
            return
        busy = self.path.startswith("/busy") and self.path not in self.failed
        self.failed.add(self.path)
        body = b'{"ok": true}'
        self.send_response(503 if busy else 200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def base() -> Iterator[str]:
    _Handler.failed.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def recorder(tmp_path: Path) -> Iterator[EventRecorder]:
    """All wire hooks installed, with a registry that lists no host."""
    writer = CapsuleWriter(run_id="run1", base_dir=tmp_path)
    writer.open()
    recorder = EventRecorder(capsule_dir=writer.capsule_dir, run_id="r", capsule_id="r")
    set_current_recorder(recorder)
    hooks = [
        cls(writer, "0" * 16, registry=UrlRegistry(patterns=[]))
        for cls in (RequestsHook, HttpxHook, Httpx2Hook, AiohttpHook, Urllib3Hook, UrllibHook)
    ]
    for hook in hooks:
        hook.install()
    try:
        yield recorder
    finally:
        for hook in reversed(hooks):
            hook.uninstall()
        set_current_recorder(None)


def _httpx(url: str, body: Any) -> None:
    httpx.post(url, json=body, follow_redirects=True)


def _httpx_async(url: str, body: Any) -> None:
    async def go() -> None:
        async with httpx.AsyncClient() as client:
            async with client.stream("POST", url, json=body, follow_redirects=True) as reply:
                await reply.aread()

    asyncio.run(go())


def _httpx2(url: str, body: Any) -> None:
    pytest.importorskip("httpx2").post(url, json=body, follow_redirects=True)


def _requests(url: str, body: Any) -> None:
    pytest.importorskip("requests").post(url, json=body)


def _aiohttp(url: str, body: Any) -> None:
    aiohttp = pytest.importorskip("aiohttp")

    async def go() -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=body) as reply:
                await reply.read()

    asyncio.run(go())


def _urllib3(url: str, body: Any) -> None:
    urllib3 = pytest.importorskip("urllib3")
    retry = urllib3.Retry(total=3, status_forcelist=[503], allowed_methods=None)
    urllib3.PoolManager().request("POST", url, body=json.dumps(body), retries=retry)


def _urllib(url: str, body: Any) -> None:
    urllib.request.urlopen(
        urllib.request.Request(url, json.dumps(body).encode()), timeout=10
    ).close()


Client = Callable[[str, Any], None]
CLIENTS: list[Client] = [
    _httpx, _httpx_async, _httpx2, _requests, _aiohttp, _urllib3, _urllib,
]


@pytest.mark.parametrize("client", CLIENTS)
def test_a_model_call_to_an_unlisted_host_is_counted_once_and_not_recorded(
    client: Client, base: str, recorder: EventRecorder, tmp_path: Path
) -> None:
    client(f"{base}/private-path/v1/messages?key=PRIVATE-KEY", MODEL)
    assert recorder.drop_counts == COUNTED
    recorder.finalize_health()
    capsule = recorder._capsule_dir
    text = "".join(p.read_text() for p in capsule.rglob("*") if p.is_file())
    assert "dropped_events" in text
    for private in ("PRIVATE", "private-path", base.removeprefix("http://")):
        assert private not in text


@pytest.mark.parametrize("client", CLIENTS)
def test_other_requests_to_an_unlisted_host_are_not_counted(
    client: Client, base: str, recorder: EventRecorder
) -> None:
    client(f"{base}/v1/messages", {"text": "a chat service, not a model"})
    client(f"{base}/v1/responses", {"form": 1})
    client(f"{base}/cars", {"model": "T", "year": 1908})
    assert recorder.drop_counts == {}


@pytest.mark.parametrize("client", [_httpx, _httpx2, _requests, _aiohttp, _urllib3])
def test_a_redirected_call_is_counted_once(
    client: Client, base: str, recorder: EventRecorder
) -> None:
    client(f"{base}/moved/v1/chat/completions", MODEL)
    assert recorder.drop_counts == COUNTED


def test_one_call_through_two_patched_clients_is_counted_once(
    base: str, recorder: EventRecorder
) -> None:
    """An httpx client whose transport sends through aiohttp, as ``httpx_aiohttp`` does."""
    aiohttp = pytest.importorskip("aiohttp")

    class OverAiohttp(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            async with aiohttp.ClientSession() as session:
                async with session.request(
                    request.method, str(request.url), data=request.content
                ) as reply:
                    return httpx.Response(reply.status, content=await reply.read())

    async def go() -> None:
        async with httpx.AsyncClient(transport=OverAiohttp()) as client:
            await client.post(f"{base}/v1/embeddings", json={"model": "m", "input": "x"})

    asyncio.run(go())
    assert recorder.drop_counts == COUNTED


def test_a_urllib3_retry_is_not_a_second_call(base: str, recorder: EventRecorder) -> None:
    _urllib3(f"{base}/busy/v1/chat/completions", MODEL)
    assert recorder.drop_counts == COUNTED


def test_a_call_an_sdk_hook_records_is_not_counted(base: str, recorder: EventRecorder) -> None:
    with sdk_call_scope("call-1"):
        _httpx(f"{base}/v1/chat/completions", MODEL)
    assert recorder.drop_counts == {}


def test_a_streamed_body_is_never_consumed_to_judge_it(
    base: str, recorder: EventRecorder
) -> None:
    pulled: list[bytes] = []

    def chunks() -> Iterator[bytes]:
        pulled.append(b"x")
        yield json.dumps(MODEL).encode()

    httpx.post(f"{base}/v1/messages", content=chunks())
    assert len(pulled) == 1  # by the client, to send it
    assert recorder.drop_counts == {}  # the documented limit
    httpx.post(f"{base}/v1/chat/completions", content=chunks())
    assert recorder.drop_counts == COUNTED  # the path is enough


@pytest.mark.parametrize(
    "path",
    [
        "/v1/chat/completions",
        "/openai/deployments/d/chat/completions?api-version=1",
        "/v1beta/models/m:generateContent",
        "/v1beta/models/m:streamGenerateContent?alt=sse",
        "/v1beta/models/m:batchEmbedContents",
        "/v1/projects/p/locations/l/publishers/anthropic/models/m:streamRawPredict",
        "/model/m/converse",
    ],
)
def test_a_path_only_a_model_api_uses_needs_no_body(path: str) -> None:
    assert note_unlisted_model_call("t", "POST", f"https://h{path}", lambda: None)
    assert not note_unlisted_model_call("t", "GET", f"https://h{path}", lambda: None)


@pytest.mark.parametrize("path", ["/v1/embeddings", "/v1/responses", "/v1/completions"])
def test_a_path_others_use_needs_a_body_that_names_a_model(path: str) -> None:
    url = f"https://h{path}"
    assert note_unlisted_model_call("t", "POST", url, lambda: b'{"model": "m", "input": "x"}')
    assert not note_unlisted_model_call("t", "POST", url, lambda: b'{"input": "x"}')


@pytest.mark.parametrize(
    "path",
    [
        "/v1/messages/count_tokens",
        "/v1/messages/count_tokens?beta=true",
        "/v1/responses/input_tokens",
        "/tokenize",
        "/v1/Detokenize/",
    ],
)
def test_counting_or_splitting_tokens_is_not_a_model_call(path: str) -> None:
    body = json.dumps({**MODEL, "prompt": "x", "input": "x"}).encode()
    assert not note_unlisted_model_call("t", "POST", f"https://h{path}", lambda: body)


@pytest.mark.parametrize(
    "path",
    ["/v1/messages", "/v1/messages?next=/tokenize", "/tokenize/v1/messages", "/v1/pretokenize"],
)
def test_a_model_call_beside_a_tokenizer_path_still_counts(path: str) -> None:
    body = json.dumps(MODEL).encode()
    assert note_unlisted_model_call("t", "POST", f"https://h{path}", lambda: body)


FINISHED = {"model": "m", "input": "q", "output": "a", "latency_ms": 3}


@pytest.mark.parametrize(
    "body",
    [
        FINISHED,
        {"model": "m", "prompt": "q", "completion": "a", "usage": {"total_tokens": 2}},
        {**MODEL, "response": {"role": "assistant", "content": "a"}, "latency": 0},
    ],
)
def test_an_upload_of_a_finished_call_is_not_a_model_call(body: dict[str, Any]) -> None:
    for given in (body, json.dumps(body).encode()):
        assert not note_unlisted_model_call("t", "POST", "https://h/api/log", lambda: given)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/log", {"model": "m", "input": "q", "output": "mp3"}),  # may be a format
        ("/api/run", {"model": "m", "input": "q", "usage": {"include": True}}),
        ("/api/run", {**FINISHED, "output": ""}),
        ("/api/run", {**FINISHED, "latency_ms": True}),
        ("/api/run", {**FINISHED, "latency_ms": "low"}),
        ("/api/run", {**FINISHED, "latency_ms": None, "usage": {"include": True}}),
        ("/api/run", {**FINISHED, "latency_ms": None, "usage": False}),
        ("/api/run", {**FINISHED, "latency_ms": None, "usage": 1}),
        ("/api/run", {**FINISHED, "latency_ms": None, "usage": {}}),
        ("/v1/responses", FINISHED),  # a path of a model API
        ("/v1/chat/completions", FINISHED),
    ],
)
def test_a_request_that_may_be_a_model_call_counts(path: str, body: dict[str, Any]) -> None:
    assert note_unlisted_model_call("t", "POST", f"https://h{path}", lambda: body)


def test_nova_capture_and_completeness_say_a_call_is_missing(base: str, tmp_path: Path) -> None:
    """The whole path: workload hook, hand-off, capture-health.json, what a user reads."""
    agent = tmp_path / "agent.py"
    agent.write_text(
        f"import httpx\nhttpx.post({base + '/v1/embeddings'!r}, "
        "json={'model': 'm', 'input': 'PRIVATE-PROMPT'})\n"
    )
    result = CliRunner().invoke(app, [
        "capture", "--no-daemon", "--output-dir", str(tmp_path / "out"),
        sys.executable, str(agent),
    ])
    assert result.exit_code == 0, result.output
    said = " ".join(result.output.split())
    assert "1 model call not recorded" in said
    assert "nothing was recorded" not in said
    (capsule,) = [p for p in (tmp_path / "out").iterdir() if (p / "capsule.yaml").exists()]
    assert compute_completeness(capsule, "r").dropped_counts == COUNTED
    streams = {s.stream: s for s in compute_coverage(capsule, "r").streams}
    assert streams["model-calls.jsonl"].state == "missing"
    assert streams["model-calls.jsonl"].missing == 1
    assert (capsule / "model-calls.jsonl").read_text() == ""
    for path in capsule.rglob("*"):
        if path.is_file():
            assert b"PRIVATE-PROMPT" not in path.read_bytes(), path
