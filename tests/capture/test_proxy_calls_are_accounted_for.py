"""A call that ``nova api-proxy`` records is not counted as a missing one as well.

The proxy listens on a host the URL registry does not list, so the hook in the client
counted each call through it, and the hook in the proxy's own HTTP client counted it once
more. The count is taken back only for a proxy that records into the same capsule.

Client, proxy and upstream run in one process here, with every wire hook installed.
"""
from __future__ import annotations

import asyncio
import http.client
import json
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from novafabric.capture._ulid import new_ulid
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import EventRecorder, set_current_recorder
from novafabric.capture.hooks._aiohttp import AiohttpHook
from novafabric.capture.hooks._httpx import HttpxHook
from novafabric.capture.hooks._requests import RequestsHook
from novafabric.capture.hooks._unlisted_host import PROXY_ACCOUNT_HEADER
from novafabric.capture.hooks._url_registry import UrlRegistry, UrlRegistryEntry
from novafabric.capture.hooks._urllib import UrllibHook
from novafabric.capture.hooks._urllib3 import Urllib3Hook
from novafabric.capture.record_roles import read_logical_model_calls
from novafabric.capture.workload_health import (
    WORKLOAD_HEALTH_PREFIX,
    ProxyAccounts,
    merge_workload_drops,
)
from novafabric.proxy.api_proxy import ApiProxy

STREAM = "model-calls.jsonl"
PATH = "/v1/chat/completions"
BODY: dict[str, Any] = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}


class _Upstream:
    """A model server the registry does not list; *headers* go out with each answer."""

    def __init__(self, capsule: Path) -> None:
        self.headers: dict[str, str] = {}
        #: The proxy's counts in the capsule while each request was being answered.
        self.held: list[int] = []
        state = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                asked = json.loads(self.rfile.read(int(self.headers["content-length"])))
                state.held.append(_held(capsule))
                self.send_response(200)
                for name, value in state.headers.items():
                    self.send_header(name, value)
                if asked.get("stream"):
                    body = b'data: {"id": "c", "choices": []}\n\ndata: [DONE]\n\n'
                    self.send_header("content-type", "text/event-stream")
                else:
                    body = b'{"id": "c", "choices": []}'
                    self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"


def _held(capsule: Path) -> int:
    """How many calls the hand-off files in *capsule* count as missing now."""
    files = capsule.glob(f"{WORKLOAD_HEALTH_PREFIX}*")
    return sum(json.loads(f.read_text())["dropped_events"].get(STREAM, 0) for f in files)


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id="run1", base_dir=tmp_path)
    writer.open()
    return writer


@pytest.fixture
def recorder(writer: CapsuleWriter) -> Iterator[EventRecorder]:
    recorder = EventRecorder(capsule_dir=writer.capsule_dir, run_id="r", capsule_id="r")
    set_current_recorder(recorder)
    hooks = [
        cls(writer, "0" * 16, registry=UrlRegistry(patterns=[]))
        for cls in (RequestsHook, HttpxHook, AiohttpHook, Urllib3Hook, UrllibHook)
    ]
    for hook in hooks:
        hook.install()
    try:
        yield recorder
    finally:
        for hook in reversed(hooks):
            hook.uninstall()
        set_current_recorder(None)


@pytest.fixture
def upstream(writer: CapsuleWriter) -> Iterator[_Upstream]:
    upstream = _Upstream(writer.capsule_dir)
    yield upstream
    upstream.server.shutdown()
    upstream.server.server_close()


Start = Callable[..., str]


@pytest.fixture
def start_proxy(upstream: _Upstream) -> Iterator[Start]:
    """Start a proxy to *upstream* and return its base URL."""
    started: list[ApiProxy] = []

    def start(writer: CapsuleWriter, accounts: ProxyAccounts | None) -> str:
        proxy = ApiProxy(
            listen_host="127.0.0.1", listen_port=0, upstream_url=upstream.base,
            writer=writer, parent_span_id="0" * 16, accounts=accounts,
        )
        threading.Thread(target=proxy.run, daemon=True).start()
        deadline = time.monotonic() + 30
        while proxy._server is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert proxy._server is not None
        started.append(proxy)
        return f"http://127.0.0.1:{proxy._server.server_address[1]}"

    yield start
    for proxy in started:
        proxy._server.shutdown()


def _httpx(url: str, body: dict[str, Any]) -> None:
    httpx.post(url, json=body)


def _httpx_async(url: str, body: dict[str, Any]) -> None:
    async def go() -> None:
        async with httpx.AsyncClient() as client:
            await client.post(url, json=body)

    asyncio.run(go())


def _requests(url: str, body: dict[str, Any]) -> None:
    pytest.importorskip("requests").post(url, json=body)


def _aiohttp(url: str, body: dict[str, Any]) -> None:
    aiohttp = pytest.importorskip("aiohttp")

    async def go() -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=body) as reply:
                await reply.read()

    asyncio.run(go())


def _urllib3(url: str, body: dict[str, Any]) -> None:
    pytest.importorskip("urllib3").PoolManager().request("POST", url, body=json.dumps(body))


def _urllib(url: str, body: dict[str, Any]) -> None:
    request = urllib.request.Request(url, json.dumps(body).encode())
    urllib.request.urlopen(request, timeout=30).close()


def _not_hooked(url: str, body: dict[str, Any]) -> None:
    """A client no hook sees, as one that is not a Python program."""
    host = url.removeprefix("http://").split("/", 1)[0]
    connection = http.client.HTTPConnection(host, timeout=30)
    connection.request("POST", PATH, json.dumps(body), {"content-type": "application/json"})
    connection.getresponse().read()
    connection.close()


def _records(writer: CapsuleWriter) -> int:
    return len((writer.capsule_dir / STREAM).read_text().splitlines())


def _missing(writer: CapsuleWriter, recorder: EventRecorder) -> int:
    """What ``nova capture`` would report: the hooks' count and the proxy's."""
    merge_workload_drops(writer.capsule_dir, recorder)
    assert not list(writer.capsule_dir.glob(f"{WORKLOAD_HEALTH_PREFIX}*"))
    return recorder.drop_counts.get(STREAM, 0)


@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize(
    "client", [_httpx, _httpx_async, _requests, _aiohttp, _urllib3, _urllib, _not_hooked]
)
def test_a_call_our_proxy_records_is_not_missing(
    client: Callable[[str, dict[str, Any]], None], streamed: bool, writer: CapsuleWriter,
    recorder: EventRecorder, upstream: _Upstream, start_proxy: Start,
) -> None:
    base = start_proxy(writer, ProxyAccounts(writer.capsule_dir))
    client(base + PATH, {**BODY, "stream": True} if streamed else BODY)
    assert _records(writer) == 1
    # Counted while it was under way: a proxy killed there leaves the call counted.
    assert upstream.held == [1]
    assert _missing(writer, recorder) == 0


def test_a_call_our_proxy_cannot_record_is_missing_once(
    writer: CapsuleWriter, recorder: EventRecorder, start_proxy: Start,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(record: dict[str, Any]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(writer, "append_model_call", refuse)
    _httpx(start_proxy(writer, ProxyAccounts(writer.capsule_dir)) + PATH, BODY)
    assert (_records(writer), _missing(writer, recorder)) == (0, 1)


def test_a_proxy_that_records_elsewhere_leaves_the_call_missing(
    writer: CapsuleWriter, recorder: EventRecorder, start_proxy: Start, tmp_path: Path,
) -> None:
    other = CapsuleWriter(run_id="other", base_dir=tmp_path)
    other.open()
    _httpx(start_proxy(other, ProxyAccounts(other.capsule_dir)) + PATH, BODY)
    assert (_records(other), _records(writer)) == (1, 0)
    assert _missing(writer, recorder) == 1


def test_any_other_loopback_server_leaves_the_call_missing(
    writer: CapsuleWriter, recorder: EventRecorder, upstream: _Upstream,
) -> None:
    """It may even send the header: only the marker in the capsule proves a proxy."""
    ours = ProxyAccounts(writer.capsule_dir).token
    claims = ["", new_ulid(), ours[:-1], f"../{ours}", "x" * 5000]
    for claim in claims:
        upstream.headers = {PROXY_ACCOUNT_HEADER: claim}
        _httpx(upstream.base + PATH, BODY)
    assert _missing(writer, recorder) == len(claims)


def test_a_call_that_got_no_answer_is_missing(
    writer: CapsuleWriter, recorder: EventRecorder
) -> None:
    ProxyAccounts(writer.capsule_dir)
    with pytest.raises(httpx.ConnectError):
        _httpx("http://127.0.0.1:1" + PATH, BODY)
    assert _missing(writer, recorder) == 1


def test_the_proxys_own_request_to_a_listed_host_is_not_a_second_call(
    writer: CapsuleWriter, upstream: _Upstream, start_proxy: Start
) -> None:
    listed = UrlRegistry(patterns=[UrlRegistryEntry(match=upstream.base, gen_ai_system="openai")])
    hook = HttpxHook(writer, "0" * 16, registry=listed)
    hook.install()
    try:
        _not_hooked(start_proxy(writer, ProxyAccounts(writer.capsule_dir)) + PATH, BODY)
    finally:
        hook.uninstall()
    assert _records(writer) == 2  # the call, and the evidence of what went over the wire
    [call] = read_logical_model_calls(writer.capsule_dir / STREAM)
    assert call["extensions"]["io.novafabric.capture_method"] == "api-proxy"


def test_the_proxy_speaks_only_for_itself(
    writer: CapsuleWriter, upstream: _Upstream, start_proxy: Start
) -> None:
    """Outside a capture it adds nothing, and it never passes on another proxy's word."""
    upstream.headers = {PROXY_ACCOUNT_HEADER: new_ulid()}
    answer = httpx.post(start_proxy(writer, None) + PATH, json=BODY)
    assert PROXY_ACCOUNT_HEADER not in answer.headers
    assert not list(writer.capsule_dir.glob(f"{WORKLOAD_HEALTH_PREFIX}*"))


def test_a_finished_capsule_takes_no_more_files(
    writer: CapsuleWriter, recorder: EventRecorder
) -> None:
    accounts = ProxyAccounts(writer.capsule_dir)
    merge_workload_drops(writer.capsule_dir, recorder)
    assert accounts.hold(STREAM) is None
    assert not list(writer.capsule_dir.glob(f"{WORKLOAD_HEALTH_PREFIX}*"))
