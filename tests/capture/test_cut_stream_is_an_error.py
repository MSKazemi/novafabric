"""A streamed response that breaks part-way is recorded as a failed call.

The wire hooks took a record's status from the HTTP status line, so a ``200``
whose body then broke read as a successful call with no error. Every raw HTTP
hook is driven here against a local server that sends a chunk of a chunked body
and closes the connection without ending it. A caller that stops reading a
healthy stream early is not a provider error, and stays a success.
"""

from __future__ import annotations

import asyncio
import gc
import http.server
import json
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

pytestmark = pytest.mark.timeout(60)

SPAN = "0" * 16
RUN_ID = "01HXCUTSTREAM00000000000000"
CHUNK = b'data: {"delta": "Bon"}\n\n'
STREAM_FAILED_EXT = "io.novafabric.stream_failed"
#: A half-written NDJSON line: what a broken Ollama stream usually ends with.
NDJSON = b'{"model": "m", "message": {"role": "assistant", "content": "Bon"}}\n{"model": "m", "mes'


@dataclass
class _Server:
    url: str
    release: threading.Event


class _Handler(http.server.BaseHTTPRequestHandler):
    """``…/cut``: one chunk, then close. ``…/held``: one chunk, then hold the body open."""

    protocol_version = "HTTP/1.1"
    server: Any

    def log_message(self, *args: Any) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 -- http.server's naming
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        data = NDJSON if self.path.startswith("/api/") else CHUNK
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()
        if not self.path.endswith("cut"):
            self.server.state.release.wait(20)
        self.close_connection = True


@pytest.fixture
def server() -> Iterator[_Server]:
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.daemon_threads = True
    state = _Server(f"http://127.0.0.1:{httpd.server_address[1]}", threading.Event())
    httpd.state = state  # type: ignore[attr-defined]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield state
    finally:
        state.release.set()
        httpd.shutdown()
        httpd.server_close()


Start = Callable[..., Path]


@pytest.fixture
def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Start]:
    """Install every built-in hook, as ``nova capture`` does; return the capsule dir."""
    from novafabric.capture.hooks import install_all, uninstall_all

    installed: list[tuple[str, EventRecorder]] = []

    def begin(system: str = "openai", **env: str) -> Path:
        registry = tmp_path / "registry.yaml"
        registry.write_text(
            "schema_version: '0.1.0'\npatterns:\n"
            f"  - match: '127.0.0.1'\n    gen_ai_system: {system}\n"
        )
        monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        uninstall_all()
        writer = CapsuleWriter(RUN_ID, tmp_path)
        writer.open()
        recorder = EventRecorder(writer.capsule_dir, RUN_ID, "capsule-1")
        set_current_recorder(recorder)
        installed.append((install_all(writer, SPAN), recorder))
        return Path(writer.capsule_dir)

    try:
        yield begin
    finally:
        for token, recorder in installed:
            uninstall_all(token)
            clear_current_recorder(recorder)
        set_current_recorder(None)


def _records(capsule: Path) -> list[dict[str, Any]]:
    path = capsule / "model-calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _assert_failed(capsule: Path, error_type: str) -> dict[str, Any]:
    (record,) = _records(capsule)
    assert record["status"] == "error"
    assert record["error"] == {
        "type": error_type,
        "message": f"the response stream failed part-way ({error_type})",
        "traceback_ref": None,
    }
    assert record["extensions"][STREAM_FAILED_EXT] is True
    return record


def _assert_success(capsule: Path) -> None:
    (record,) = _records(capsule)
    assert record["status"] == "success"
    assert "error" not in record
    assert STREAM_FAILED_EXT not in record.get("extensions", {})


#: Wire recording on (the response body is copied) and off (only the outcome is seen).
RECORDING = [{}, {"NOVAFABRIC_CAPTURE_WIRE_RESPONSES": "off"}]


# ── httpx / httpx2 ───────────────────────────────────────────────────────────


def _httpx_read(module: str, url: str, *, cut: bool, is_async: bool) -> str | None:
    """Read the stream to the failure (*cut*) or one chunk only; the error's name."""
    lib = pytest.importorskip(module)

    def sync() -> str | None:
        with lib.Client() as client, client.stream("POST", url, json={"model": "m"}) as resp:
            try:
                for _ in resp.iter_raw():
                    if not cut:
                        break
            except lib.HTTPError as exc:
                return type(exc).__name__
        return None

    async def run() -> str | None:
        async with lib.AsyncClient() as client:
            async with client.stream("POST", url, json={"model": "m"}) as resp:
                try:
                    async for _ in resp.aiter_raw():
                        if not cut:
                            break
                except lib.HTTPError as exc:
                    return type(exc).__name__
        return None

    return asyncio.run(run()) if is_async else sync()


@pytest.mark.parametrize("env", RECORDING, ids=["recording", "recording-off"])
@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("module", ["httpx", "httpx2"])
def test_httpx_a_cut_stream_is_an_error(
    server: _Server, start: Start, module: str, is_async: bool, env: dict[str, str]
) -> None:
    pytest.importorskip(module)
    capsule = start(**env)
    raised = _httpx_read(module, server.url + "/v1/cut", cut=True, is_async=is_async)
    assert raised == "RemoteProtocolError"
    _assert_failed(capsule, raised)


@pytest.mark.parametrize("env", RECORDING, ids=["recording", "recording-off"])
@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
def test_httpx_stopping_early_is_not_an_error(
    server: _Server, start: Start, is_async: bool, env: dict[str, str]
) -> None:
    capsule = start(**env)
    assert _httpx_read("httpx", server.url + "/v1/held", cut=False, is_async=is_async) is None
    _assert_success(capsule)


def test_httpx_ollama_stream_cut_inside_a_line_is_an_error(
    server: _Server, start: Start
) -> None:
    capsule = start("ollama")
    raised = _httpx_read("httpx", server.url + "/api/cut", cut=True, is_async=False)
    assert raised == "RemoteProtocolError"
    # The NDJSON path records any stream exception, under the library's own message.
    (record,) = _records(capsule)
    assert record["status"] == "error"
    assert record["error"]["type"] == raised


# ── requests ─────────────────────────────────────────────────────────────────


def _requests_read(url: str, *, cut: bool) -> str | None:
    import requests

    with requests.post(url, json={"model": "m"}, stream=True) as resp:
        try:
            for _ in resp.iter_content(chunk_size=None):
                if not cut:
                    break
        except requests.RequestException as exc:
            return type(exc).__name__
    return None


#: A generic-wire call, one with recording off, and one a dedicated surface claims
#: (no body is copied through requests for it).
REQUESTS_CASES = [("openai", {}), ("openai", RECORDING[1]), ("aws.bedrock", {})]


@pytest.mark.parametrize(
    ("system", "env"), REQUESTS_CASES, ids=["recording", "recording-off", "request-only"]
)
def test_requests_a_cut_stream_is_an_error(
    server: _Server, start: Start, system: str, env: dict[str, str]
) -> None:
    capsule = start(system, **env)
    path = "/model/m/invoke-cut" if system == "aws.bedrock" else "/v1/cut"
    assert _requests_read(server.url + path, cut=True) == "ChunkedEncodingError"
    _assert_failed(capsule, "ProtocolError")  # the transport's error, below requests


@pytest.mark.parametrize(
    ("system", "env"), REQUESTS_CASES, ids=["recording", "recording-off", "request-only"]
)
def test_requests_stopping_early_is_not_an_error(
    server: _Server, start: Start, system: str, env: dict[str, str]
) -> None:
    capsule = start(system, **env)
    path = "/model/m/invoke-held" if system == "aws.bedrock" else "/v1/held"
    assert _requests_read(server.url + path, cut=False) is None
    _assert_success(capsule)


# ── urllib3 ──────────────────────────────────────────────────────────────────


def _urllib3_read(url: str, *, cut: bool) -> str | None:
    import urllib3

    with urllib3.PoolManager() as pool:
        resp = pool.request("POST", url, body=b'{"model": "m"}', preload_content=False)
        try:
            for _ in resp.stream():
                if not cut:
                    break
        except urllib3.exceptions.HTTPError as exc:
            return type(exc).__name__
        finally:
            resp.close()
    return None


def test_urllib3_a_cut_stream_is_an_error(server: _Server, start: Start) -> None:
    from novafabric.replay._contract import model_queues

    capsule = start()
    assert _urllib3_read(server.url + "/v1/cut", cut=True) == "ProtocolError"
    record = _assert_failed(capsule, "ProtocolError")
    # A wire record never takes a place in an SDK's replay queue.
    assert not any(model_queues([record]).values())


def test_urllib3_a_cut_bedrock_stream_is_an_error(server: _Server, start: Start) -> None:
    capsule = start("aws.bedrock")
    url = server.url + "/model/m/converse-stream?cut"
    assert _urllib3_read(url, cut=True) == "ProtocolError"
    # Bedrock's own error block, under the library's message.
    (record,) = _records(capsule)
    assert record["status"] == "error"
    assert record["error"]["type"] == "ProtocolError"


def test_urllib3_stopping_early_is_not_an_error(server: _Server, start: Start) -> None:
    capsule = start()
    assert _urllib3_read(server.url + "/v1/held", cut=False) is None
    _assert_success(capsule)


# ── aiohttp ──────────────────────────────────────────────────────────────────

#: Default level (request only), the content opt-in, and the opt-in with recording off.
AIOHTTP_ENVS = [
    {},
    {"NOVA_CAPTURE_LEVEL": "forensic"},
    {"NOVA_CAPTURE_LEVEL": "forensic", **RECORDING[1]},
]
AIOHTTP_IDS = ["default", "forensic", "forensic-recording-off"]


def _aiohttp_read(url: str, *, cut: bool) -> str | None:
    aiohttp = pytest.importorskip("aiohttp")

    async def run() -> str | None:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json={"model": "m"}) as resp:
                try:
                    async for _ in resp.content.iter_any():
                        if not cut:
                            break
                except aiohttp.ClientError as exc:
                    return type(exc).__name__
        return None

    return asyncio.run(run())


@pytest.mark.parametrize("env", AIOHTTP_ENVS, ids=AIOHTTP_IDS)
def test_aiohttp_a_cut_stream_is_an_error(
    server: _Server, start: Start, env: dict[str, str]
) -> None:
    from novafabric.replay._contract import model_queues

    capsule = start(**env)
    raised = _aiohttp_read(server.url + "/v1/cut", cut=True)
    assert raised == "ClientPayloadError"
    record = _assert_failed(capsule, raised)
    assert not any(model_queues([record]).values())


@pytest.mark.parametrize("env", AIOHTTP_ENVS, ids=AIOHTTP_IDS)
def test_aiohttp_stopping_early_is_not_an_error(
    server: _Server, start: Start, env: dict[str, str]
) -> None:
    capsule = start(**env)
    assert _aiohttp_read(server.url + "/v1/held", cut=False) is None
    _assert_success(capsule)


def test_aiohttp_a_cut_response_never_released_is_an_error(
    server: _Server, start: Start
) -> None:
    aiohttp = pytest.importorskip("aiohttp")
    capsule = start()

    async def run() -> None:
        async with aiohttp.ClientSession() as session:
            resp = await session.post(server.url + "/v1/cut", json={"model": "m"})
            await asyncio.sleep(0.2)  # the break arrives before any read
            with pytest.raises(aiohttp.ClientError):
                await resp.content.read()
            del resp
            gc.collect()

    asyncio.run(run())
    _assert_failed(capsule, "ClientPayloadError")


# ── what a content policy keeps ──────────────────────────────────────────────


def test_a_minimized_record_keeps_the_broken_stream_marker(tmp_path: Path) -> None:
    from novafabric.capture._content_policy import resolve_run_content_policy
    from novafabric.capture._content_projection import apply_content_policy

    record = {
        "status": "error",
        "gen_ai.system": "openai",
        "error": {"type": "ProtocolError", "message": "m", "traceback_ref": None},
        "extensions": {STREAM_FAILED_EXT: True},
    }
    policy = resolve_run_content_policy(preview=True, level="standard", key_dir=tmp_path)
    projected, _ = apply_content_policy(record, policy)
    assert projected["extensions"][STREAM_FAILED_EXT] is True
