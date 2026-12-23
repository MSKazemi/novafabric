"""Model calls over ``aiohttp``: recorded with their response, served back from the
capsule (ADR-0324, experimental).

Capture and replay run in this process. The provider is a loopback server during
capture and is shut down before replay, so a served answer can only be the recorded
one. Bodies are stored only with ``NOVA_CAPTURE_LEVEL=forensic``, which the fixture
sets; the default is covered by its own cases. Two run the whole ``nova capture`` /
``nova replay`` path.
"""

from __future__ import annotations

import asyncio
import gc
import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._aiohttp import AiohttpHook
from novafabric.capture.hooks._httpx import HttpxHook
from novafabric.cli.main import app
from novafabric.replay._contract import ReplayEventLog, read_events
from novafabric.replay._dispatcher import MockModelDispatcher
from novafabric.replay._errors import (
    ReplayQueueExhaustedError,
    ReplayWireRequestMismatchError,
)

aiohttp = pytest.importorskip("aiohttp")

RESPONSE = "io.novafabric.wire.response"
REQUEST = "io.novafabric.wire.request"
NOT_RECORDED = "io.novafabric.response_not_recorded"
RUN_ID = "01K0000000000000000000000A"
SECRET = "sk-ant-api03-" + "Q7w9" * 24
SSE = ['data: {"delta": "one"}\n\n', 'data: {"delta": "two"}\n\n', "data: [DONE]\n\n"]


class _Provider(BaseHTTPRequestHandler):
    """Answers by path. ``server.hits`` lists what reached it."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: object) -> None:
        pass

    def _send(self, status: int, body: bytes, *headers: tuple[str, str]) -> None:
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("content-length", 0)))
        self.server.hits.append(self.path)  # type: ignore[attr-defined]
        if "/empty" in self.path:
            self._send(204, b"")
        elif "/limited" in self.path:
            self._send(429, b'{"error": "slow down"}', ("content-type", "application/json"),
                       ("retry-after", "1"))
        elif "/moved" in self.path:
            self._send(307, b"", ("location", "/mistral/v1/chat"))
        elif "/stream" in self.path:
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            for event in SSE:
                data = event.encode()
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        else:
            body = json.dumps({"answer": "recorded", "echo": SECRET}).encode()
            self._send(200, body, ("content-type", "application/json"),
                       ("set-cookie", "session=private"), ("x-request-id", "req-1"))


@pytest.fixture
def provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    registry = tmp_path / "url_registry.yaml"
    registry.write_text(
        'schema_version: "0.1.0"\npatterns:\n'
        "  - match: '^http://127\\.0\\.0\\.1:[0-9]+/mistral/'\n"
        "    match_kind: regex\n    gen_ai_system: mistral\n"
        "  - match: '^http://127\\.0\\.0\\.1:[0-9]+/ollama/'\n"
        "    match_kind: regex\n    gen_ai_system: ollama\n"
    )
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    for var in ("NOVAFABRIC_CAPTURE_WIRE_RESPONSES", "HTTP_PROXY", "HTTPS_PROXY",
                "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Provider)
    server.hits = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.base = f"http://127.0.0.1:{server.server_address[1]}"  # type: ignore[attr-defined]

    def stop() -> None:
        server.shutdown()
        server.server_close()

    server.stop = stop  # type: ignore[attr-defined]
    yield server
    stop()


def _capture(tmp_path: Path, workload: Any, hook_class: type = AiohttpHook) -> list[dict[str, Any]]:
    writer = CapsuleWriter(RUN_ID, tmp_path / hook_class.__name__)
    writer.open()
    hook = hook_class(writer=writer, parent_span_id="0" * 16)
    hook.install()
    try:
        asyncio.run(workload())
        gc.collect()
    finally:
        hook.uninstall()
    path = writer.capsule_dir / "model-calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _replay(
    tmp_path: Path, records: list[dict[str, Any]], workload: Any, *, policy: str = "fail"
) -> list[dict[str, Any]]:
    log = tmp_path / "events.jsonl"
    dispatcher = MockModelDispatcher(
        records, divergence_policy=policy, events=ReplayEventLog(str(log))
    )
    dispatcher.install()
    try:
        asyncio.run(workload())
    finally:
        dispatcher.uninstall()
    return read_events(log)


async def _post(url: str, prompt: str = "q", **session_options: Any) -> dict[str, Any]:
    async with aiohttp.ClientSession(**session_options) as session:
        async with session.post(url, json={"model": "m", "prompt": prompt}) as reply:
            return {
                "status": reply.status,
                "type": reply.headers["content-type"],
                "length": reply.content_length,
                "body": await reply.json(),
            }


def _set_level(monkeypatch: pytest.MonkeyPatch, level: str | None) -> None:
    if level is None:
        monkeypatch.delenv("NOVA_CAPTURE_LEVEL")
    else:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)


@pytest.mark.parametrize("level", [None, "minimal", "standard", "air_gapped", "FORENSIC"])
def test_without_the_opt_in_no_body_is_stored(
    tmp_path: Path, provider: Any, monkeypatch: pytest.MonkeyPatch, level: str | None
) -> None:
    """The record holds no response, match key or ``params``. It is written when the
    read of the body ends, not at the headers, so a body that breaks is not a success."""
    _set_level(monkeypatch, level)
    calls = tmp_path / AiohttpHook.__name__ / "model-calls.jsonl"
    written_at_headers: list[bool] = []

    async def workload() -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                provider.base + "/mistral/v1/chat", params={"key": "param-value"},
                json={"model": "m"},
            ) as reply:
                written_at_headers.extend(p.stat().st_size > 0 for p in tmp_path.rglob(calls.name))
                await reply.read()

    (record,) = _capture(tmp_path, workload)

    assert written_at_headers in ([], [False])  # no record, or no file, before the read
    assert record["status"] == "success"
    ext = record["extensions"]
    assert ext[NOT_RECORDED] == "aiohttp responses are not recorded"
    assert not {RESPONSE, REQUEST, "io.novafabric.api_surface"} & set(ext)
    stored = json.dumps(record)
    assert "recorded\\" not in stored and SECRET not in stored and "param-value" not in stored


def test_a_form_data_request_is_recorded_without_its_response(
    tmp_path: Path, provider: Any
) -> None:
    async def workload() -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                provider.base + "/mistral/v1/chat", data=aiohttp.FormData({"model": "m"})
            ) as reply:
                await reply.read()

    (record,) = _capture(tmp_path, workload)

    assert RESPONSE not in record["extensions"]
    assert "cannot be read without consuming" in record["extensions"][NOT_RECORDED]


def test_a_call_is_recorded_with_its_response_and_served_without_the_provider(
    tmp_path: Path, provider: Any
) -> None:
    url = provider.base + "/mistral/v1/chat"
    seen: list[dict[str, Any]] = []

    async def workload() -> None:
        seen.append(await _post(url))

    (record,) = _capture(tmp_path, workload)
    ext = record["extensions"]
    assert ext["io.novafabric.api_surface"] == "generic-wire"
    assert ext[REQUEST]["method"] == "POST"
    assert ext[REQUEST]["path"] == "/mistral/v1/chat"
    response = ext[RESPONSE]
    assert response["status"] == 200 and response["complete"] is True
    assert response["streamed"] is False
    assert json.loads("".join(response["chunks"])) == seen[0]["body"]
    headers = dict(response["headers"])
    assert headers["x-request-id"] == "req-1" and "set-cookie" not in headers

    provider.stop()
    events = _replay(tmp_path, [record], workload)

    assert seen[1] == seen[0]
    assert provider.hits == ["/mistral/v1/chat"]
    names = [e["event"] for e in events]
    assert names.count("model_served") == 1 and "model_live" not in names


def test_the_record_holds_what_the_httpx_record_holds(tmp_path: Path, provider: Any) -> None:
    """Same call, same fields: aiohttp stores no more content than httpx does."""
    httpx = pytest.importorskip("httpx")
    url = provider.base + "/mistral/v1/chat"
    body = {"model": "m", "prompt": "q"}

    async def over_aiohttp() -> None:
        await _post(url)

    async def over_httpx() -> None:
        async with httpx.AsyncClient() as client:
            await client.post(url, json=body)

    (mine,) = _capture(tmp_path, over_aiohttp)
    (theirs,) = _capture(tmp_path, over_httpx, HttpxHook)

    assert sorted(mine) == sorted(theirs)
    assert sorted(mine["extensions"]) == sorted(theirs["extensions"])
    assert mine["extensions"][REQUEST]["digest"] == theirs["extensions"][REQUEST]["digest"]
    assert mine["extensions"][RESPONSE]["chunks"] == theirs["extensions"][RESPONSE]["chunks"]


def test_recording_off_stores_no_body_and_the_record_is_not_served(
    tmp_path: Path, provider: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_CAPTURE_WIRE_RESPONSES", "off")

    async def workload() -> None:
        await _post(provider.base + "/mistral/v1/chat")

    (record,) = _capture(tmp_path, workload)

    assert RESPONSE not in record["extensions"]
    assert "NOVAFABRIC_CAPTURE_WIRE_RESPONSES" in record["extensions"][NOT_RECORDED]
    assert SECRET not in json.dumps(record)


@pytest.mark.parametrize("how", ["lines", "chunked", "any", "chunks", "text"])
def test_a_stream_is_served_as_delivered(tmp_path: Path, provider: Any, how: str) -> None:
    url = provider.base + "/mistral/v1/stream"
    seen: list[bytes] = []

    async def workload() -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json={"stream": True}) as reply:
                if how == "lines":
                    seen.append(b"".join([line async for line in reply.content]))
                elif how == "chunked":
                    seen.append(b"".join([c async for c in reply.content.iter_chunked(5)]))
                elif how == "any":
                    seen.append(b"".join([c async for c in reply.content.iter_any()]))
                elif how == "chunks":
                    seen.append(b"".join([c async for c, _ in reply.content.iter_chunks()]))
                else:
                    seen.append((await reply.text()).encode())

    (record,) = _capture(tmp_path, workload)
    response = record["extensions"][RESPONSE]
    assert response["streamed"] is True and response["complete"] is True
    assert "".join(response["chunks"]) == "".join(SSE)

    provider.stop()
    _replay(tmp_path, [record], workload)

    assert seen == ["".join(SSE).encode()] * 2
    assert provider.hits == ["/mistral/v1/stream"]


def test_a_stream_left_early_records_and_serves_what_was_read(
    tmp_path: Path, provider: Any
) -> None:
    seen: list[bytes] = []

    async def workload() -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(provider.base + "/mistral/v1/stream", json={}) as reply:
                seen.append(await reply.content.readline())

    (record,) = _capture(tmp_path, workload)
    response = record["extensions"][RESPONSE]
    assert response["complete"] is False
    assert "".join(response["chunks"]).startswith(SSE[0].split("\n")[0])

    provider.stop()
    _replay(tmp_path, [record], workload)

    assert seen[1] == seen[0] != b""


def test_a_request_the_capsule_does_not_hold_is_refused(tmp_path: Path, provider: Any) -> None:
    url = provider.base + "/mistral/v1/chat"

    async def workload() -> None:
        await _post(url)

    records = _capture(tmp_path, workload)
    provider.stop()

    async def changed() -> None:
        with pytest.raises(ReplayWireRequestMismatchError):
            await _post(url, prompt="something else")

    async def one_more() -> None:
        await _post(url)
        with pytest.raises(ReplayQueueExhaustedError):
            await _post(url)

    async def unreadable() -> None:
        async with aiohttp.ClientSession() as session:
            with pytest.raises(ReplayWireRequestMismatchError):
                await session.post(url, data=aiohttp.FormData({"a": "b"}))

    for workload_ in (changed, one_more, unreadable):
        _replay(tmp_path, records, workload_)
    assert provider.hits == ["/mistral/v1/chat"]


def test_permissive_runs_a_changed_request_live_and_counts_it(
    tmp_path: Path, provider: Any
) -> None:
    url = provider.base + "/mistral/v1/chat"

    async def workload() -> None:
        await _post(url)

    records = _capture(tmp_path, workload)

    async def changed() -> None:
        await _post(url, prompt="something else")

    events = _replay(tmp_path, records, changed, policy="warn")

    assert provider.hits == ["/mistral/v1/chat"] * 2
    assert [e["event"] for e in events if e["event"] == "model_live"] == ["model_live"]


@pytest.mark.parametrize("option", [False, True])
def test_a_recorded_http_error_is_served_with_raise_for_status_applied(
    tmp_path: Path, provider: Any, option: bool
) -> None:
    seen: list[tuple[int, str]] = []

    async def workload() -> None:
        async with aiohttp.ClientSession(raise_for_status=option) as session:
            try:
                async with session.post(provider.base + "/mistral/limited", json={}) as reply:
                    seen.append((reply.status, reply.headers["retry-after"]))
                    reply.raise_for_status()
            except aiohttp.ClientResponseError as exc:
                seen.append((exc.status, exc.headers["retry-after"]))  # type: ignore[index]

    (record,) = _capture(tmp_path, workload)
    assert record["extensions"][RESPONSE]["status"] == 429
    assert record["status"] == "error"
    captured = list(seen)
    seen.clear()

    provider.stop()
    _replay(tmp_path, [record], workload)

    assert seen == captured and captured


def test_params_base_url_and_string_bodies_match_at_replay(
    tmp_path: Path, provider: Any
) -> None:
    seen: list[str] = []

    async def workload() -> None:
        async with aiohttp.ClientSession(base_url=provider.base) as session:
            async with session.post(
                "/mistral/v1/chat", params={"v": "2"}, data='{"prompt": "s"}'
            ) as reply:
                seen.append(await reply.text())
            async with session.post("/mistral/v1/chat", data={"prompt": "form"}) as reply:
                seen.append(await reply.text())

    records = _capture(tmp_path, workload)
    assert [RESPONSE in r["extensions"] for r in records] == [True, True]

    provider.stop()
    _replay(tmp_path, records, workload)

    assert seen[2:] == seen[:2]


def test_an_empty_body_and_an_ollama_path_are_served(tmp_path: Path, provider: Any) -> None:
    seen: list[tuple[int, bytes]] = []

    async def workload() -> None:
        async with aiohttp.ClientSession() as session:
            for path in ("/mistral/empty", "/ollama/api/chat"):
                async with session.post(provider.base + path, json={"stream": False}) as reply:
                    seen.append((reply.status, await reply.read()))

    records = _capture(tmp_path, workload)
    assert [RESPONSE in r["extensions"] for r in records] == [True, True]

    provider.stop()
    _replay(tmp_path, records, workload)

    assert seen[2:] == seen[:2]
    assert seen[0] == (204, b"")


def test_a_redirected_response_is_not_recorded(tmp_path: Path, provider: Any) -> None:
    async def workload() -> None:
        await _post(provider.base + "/mistral/moved")

    (record,) = _capture(tmp_path, workload)

    assert RESPONSE not in record["extensions"]
    assert record["extensions"][NOT_RECORDED] == "the request was redirected"


def _nova_capture(
    tmp_path: Path, provider: Any, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path]:
    """``(capsule, output file)`` of an aiohttp agent run under ``nova capture``."""
    agent = tmp_path / "agent.py"
    agent.write_text(
        "import asyncio, json, os, aiohttp\n"
        "async def run():\n"
        "    async with aiohttp.ClientSession() as session:\n"
        "        body = {'model': 'm', 'messages': [{'role': 'user', 'content': 'q'}]}\n"
        "        async with session.post(os.environ['URL'], json=body) as reply:\n"
        "            return (await reply.json())['answer']\n"
        "with open(os.environ['OUT'], 'w') as fh:\n"
        "    fh.write(asyncio.run(run()))\n"
    )
    out, runs = tmp_path / "out.txt", tmp_path / "runs"
    monkeypatch.setenv("URL", provider.base + "/mistral/v1/chat")
    monkeypatch.setenv("OUT", str(out))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    result = CliRunner().invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    return capsule, out


def _nova_replay(tmp_path: Path, capsule: Path) -> tuple[Any, dict[str, Any]]:
    replays = tmp_path / "replays"
    result = CliRunner().invoke(app, ["replay", str(capsule), "-o", str(replays)])
    (made,) = list(replays.iterdir())
    return result, yaml.safe_load((made / "replay_result.yaml").read_text())


def test_a_default_capture_is_refused_on_replay(
    tmp_path: Path, provider: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_level(monkeypatch, None)
    capsule, out = _nova_capture(tmp_path, provider, monkeypatch)
    out.unlink()

    result, report = _nova_replay(tmp_path, capsule)

    assert result.exit_code == 1, result.output
    assert report["error"]["type"] == "ModelSurfaceNotServable"
    assert not out.exists() and provider.hits == ["/mistral/v1/chat"]


def test_nova_capture_and_replay_serve_the_call_and_redact_the_secret(
    tmp_path: Path, provider: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, out = _nova_capture(tmp_path, provider, monkeypatch)
    captured = out.read_text()
    out.unlink()
    assert SECRET not in (capsule / "model-calls.jsonl").read_text()

    provider.stop()
    _set_level(monkeypatch, None)  # replay needs no opt-in
    result, report = _nova_replay(tmp_path, capsule)
    assert result.exit_code == 0, (result.output, report)
    assert out.read_text() == captured
    assert report["status"] == "success"
    assert report["model_calls_mocked"] == 1
    assert report["replay_contract"]["model_calls_live"] == 0
    assert report["replay_contract"]["network_connections_live"] == 0
    assert provider.hits == ["/mistral/v1/chat"]
