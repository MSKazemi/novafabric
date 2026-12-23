"""A response the workload still holds unread when capture ends is still recorded.

The wire hooks write an unread response's record when its read ends, so that a
body that breaks is not a success. A read that never ends must not lose the call:
the record is written when the capture ends -- released in process, or with the
``nova capture`` child's interpreter -- as ``partial``, and replay never serves it.
"""

from __future__ import annotations

import asyncio
import contextvars
import http.server
import json
import subprocess
import sys
import textwrap
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import (
    EventRecorder,
    clear_current_recorder,
    set_current_recorder,
)
from novafabric.replay._contract import model_queues
from novafabric.replay._servability import is_servable

pytestmark = pytest.mark.timeout(60)

SPAN = "0" * 16
RUN_ID = "01HXUNREAD00000000000000000"
CHUNK = b'{"model": "m", "message": {"role": "assistant", "content": "Bon"}}\n'
NOT_READ = "the response body was not read to its end before capture ended"
NOT_RECORDED = "io.novafabric.response_not_recorded"


class _Handler(http.server.BaseHTTPRequestHandler):
    """One chunk of a chunked body, then the body is held open."""

    protocol_version = "HTTP/1.1"
    server: Any

    def log_message(self, *args: Any) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 -- http.server's naming
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.write(b"%x\r\n%s\r\n" % (len(CHUNK), CHUNK))
        self.wfile.flush()
        self.server.release.wait(20)
        self.close_connection = True


@dataclass
class _Server:
    url: str


@pytest.fixture
def server() -> Iterator[_Server]:
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.daemon_threads = True
    httpd.release = threading.Event()  # type: ignore[attr-defined]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield _Server(f"http://127.0.0.1:{httpd.server_address[1]}")
    finally:
        httpd.release.set()  # type: ignore[attr-defined]
        httpd.shutdown()
        httpd.server_close()


def _registry(tmp_path: Path, system: str) -> Path:
    path = tmp_path / "registry.yaml"
    path.write_text(
        "schema_version: '0.1.0'\npatterns:\n"
        f"  - match: '127.0.0.1'\n    gen_ai_system: {system}\n"
    )
    return path


# ── one holder per hook: take the response, do not finish it, end the capture ──

End = Callable[[], None]


def _httpx(module: str) -> Callable[[str, End], None]:
    def hold(url: str, end: End) -> None:
        lib = pytest.importorskip(module)
        with lib.Client() as client:
            response = client.send(client.build_request("POST", url, json={}), stream=True)
            end()
            response.close()

    return hold


def _httpx_async(url: str, end: End) -> None:
    import httpx

    async def run() -> None:
        async with httpx.AsyncClient() as client:
            response = await client.send(
                client.build_request("POST", url, json={}), stream=True)
            end()
            await response.aclose()

    asyncio.run(run())


def _requests(url: str, end: End) -> None:
    import requests

    response = requests.post(url, json={}, stream=True)
    end()
    response.close()


def _requests_read_in_part(url: str, end: End) -> None:
    import requests

    response = requests.post(url, json={}, stream=True)
    next(response.iter_content(chunk_size=None))
    end()
    response.close()


def _urllib3(url: str, end: End) -> None:
    import urllib3

    with urllib3.PoolManager() as pool:
        response = pool.request("POST", url, body=b"{}", preload_content=False)
        end()
        response.close()


def _aiohttp(url: str, end: End) -> None:
    aiohttp = pytest.importorskip("aiohttp")

    async def run() -> None:
        async with aiohttp.ClientSession() as session:
            response = await session.post(url, json={})
            end()
            response.close()

    asyncio.run(run())


RECORDING_OFF = {"NOVAFABRIC_CAPTURE_WIRE_RESPONSES": "off"}
FORENSIC = {"NOVA_CAPTURE_LEVEL": "forensic"}
BEDROCK = "/model/m/converse-stream"

HOLDERS: dict[str, tuple[Callable[[str, End], None], str, str, dict[str, str]]] = {
    "httpx": (_httpx("httpx"), "openai", "/v1/x", {}),
    "httpx2": (_httpx("httpx2"), "openai", "/v1/x", {}),
    "httpx-async": (_httpx_async, "openai", "/v1/x", {}),
    "httpx-recording-off": (_httpx("httpx"), "openai", "/v1/x", RECORDING_OFF),
    "httpx-ollama": (_httpx("httpx"), "ollama", "/api/chat", {}),
    "requests": (_requests, "openai", "/v1/x", {}),
    "requests-recording-off": (_requests, "openai", "/v1/x", RECORDING_OFF),
    "requests-request-only": (_requests, "aws.bedrock", BEDROCK, {}),
    "requests-read-in-part": (_requests_read_in_part, "openai", "/v1/x", {}),
    "urllib3": (_urllib3, "openai", "/v1/x", {}),
    "urllib3-bedrock": (_urllib3, "aws.bedrock", BEDROCK, {}),
    "aiohttp": (_aiohttp, "openai", "/v1/x", {}),
    "aiohttp-forensic": (_aiohttp, "openai", "/v1/x", FORENSIC),
}


@pytest.mark.parametrize("name", list(HOLDERS))
def test_a_response_held_unread_is_recorded_when_capture_ends(
    server: _Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    from novafabric.capture.hooks import install_all, uninstall_all

    hold, system, path, env = HOLDERS[name]
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(_registry(tmp_path, system)))
    for var, value in env.items():
        monkeypatch.setenv(var, value)
    uninstall_all()
    writer = CapsuleWriter(RUN_ID, tmp_path)
    writer.open()
    recorder = EventRecorder(writer.capsule_dir, RUN_ID, "capsule-1")
    set_current_recorder(recorder)
    token = install_all(writer, SPAN)
    calls = Path(writer.capsule_dir) / "model-calls.jsonl"
    at_end: list[str] = []

    def end() -> None:
        uninstall_all(token)
        at_end.append(calls.read_text() if calls.exists() else "")

    try:
        hold(server.url + path, end)
    finally:
        uninstall_all(token)
        clear_current_recorder(recorder)
        set_current_recorder(None)
    (record,) = [json.loads(line) for line in at_end[0].splitlines()]
    assert record["status"] == "partial"
    assert "error" not in record
    assert record["extensions"][NOT_RECORDED] == NOT_READ
    assert "io.novafabric.wire.response" not in record["extensions"]
    assert not is_servable(record)
    assert not any(model_queues([record]).values())
    # Closing the response afterwards writes nothing more.
    assert calls.read_text() == at_end[0]


def test_releasing_one_capture_leaves_anothers_unread_response_open(
    server: _Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import requests

    from novafabric.capture.hooks import install_all, uninstall_all

    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(_registry(tmp_path, "openai")))
    uninstall_all()
    runs: list[tuple[contextvars.Context, str, Path]] = []
    for name in ("mine", "other"):
        writer = CapsuleWriter(RUN_ID, tmp_path / name)
        writer.open()
        context = contextvars.copy_context()
        token = context.run(install_all, writer, SPAN)
        runs.append((context, token, Path(writer.capsule_dir) / "model-calls.jsonl"))
    (mine, my_token, my_calls), (other, other_token, other_calls) = runs
    try:
        response = mine.run(requests.post, server.url + "/v1/x", json={}, stream=True)
        other.run(uninstall_all, other_token)
        assert not my_calls.exists() or not my_calls.read_text()
        mine.run(uninstall_all, my_token)
        response.close()
    finally:
        uninstall_all()
    assert [json.loads(line)["status"] for line in my_calls.read_text().splitlines()] == [
        "partial"]
    assert not other_calls.exists() or not other_calls.read_text()


#: What a ``nova capture`` child does: hooks for the whole process, never released.
CHILD = textwrap.dedent(
    """
    import asyncio, sys
    from pathlib import Path
    import aiohttp, httpx, requests, urllib3
    from novafabric.capture.capsule import CapsuleWriter
    from novafabric.capture.hooks import install_all

    base, out, url = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    writer = CapsuleWriter("01HXUNREAD00000000000000000", out)
    writer.open()
    Path(base).write_text(str(writer.capsule_dir))
    install_all(writer, "0" * 16, process_wide=True)

    client = httpx.Client()
    a = client.send(client.build_request("POST", url + "/1", json={}), stream=True)
    b = requests.post(url + "/2", json={}, stream=True)
    c = urllib3.PoolManager().request("POST", url + "/3", body=b"{}", preload_content=False)
    loop = asyncio.new_event_loop()
    async def post():
        session = aiohttp.ClientSession()
        return session, await session.post(url + "/4", json={})
    d = loop.run_until_complete(post())
    """
)


def test_a_capture_child_that_exits_records_every_unread_response(
    server: _Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("aiohttp")
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(_registry(tmp_path, "openai")))
    script = tmp_path / "child.py"
    script.write_text(CHILD)
    where = tmp_path / "capsule-dir"
    subprocess.run(
        [sys.executable, str(script), str(where), str(tmp_path), server.url],
        check=True, timeout=40,
    )
    lines = (Path(where.read_text()) / "model-calls.jsonl").read_text().splitlines()
    records = [json.loads(line) for line in lines]
    # In the order the calls were made: replay reads the stream in that order.
    assert [r["endpoint"].rsplit("/", 1)[-1] for r in records] == ["1", "2", "3", "4"]
    assert [r["status"] for r in records] == ["partial"] * 4
    assert [r["extensions"][NOT_RECORDED] for r in records] == [NOT_READ] * 4
