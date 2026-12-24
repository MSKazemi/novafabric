"""A call a hook cannot record must not read as a complete capsule.

``urllib.request`` has no recording hook, and the ``aiohttp`` hook records no
response; the capsule says so.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import EventRecorder, set_current_recorder
from novafabric.capture.hooks._aiohttp import AiohttpHook
from novafabric.capture.hooks._ollama import RESPONSE_NOT_RECORDED_EXT
from novafabric.capture.hooks._url_registry import UrlRegistry, UrlRegistryEntry
from novafabric.capture.hooks._urllib import UrllibHook
from novafabric.cli.capture import REQUIRE_REPLAYABLE_EXIT
from novafabric.cli.main import app
from novafabric.replay._replayability_summary import assess_capsule


class _Handler(BaseHTTPRequestHandler):
    def _reply(self) -> None:
        self.rfile.read(int(self.headers.get("content-length", 0)))
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET = _reply

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1/chat/completions"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id="run1", base_dir=tmp_path)
    writer.open()
    return writer


@pytest.fixture
def recorder(writer: CapsuleWriter) -> Iterator[EventRecorder]:
    recorder = EventRecorder(capsule_dir=writer.capsule_dir, run_id="r", capsule_id="r")
    set_current_recorder(recorder)
    try:
        yield recorder
    finally:
        set_current_recorder(None)


def _registry(url: str) -> UrlRegistry:
    host = url.split("/")[2]
    return UrlRegistry(patterns=[UrlRegistryEntry(match=host, gen_ai_system="openai", transport="http")])


def _post(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, b"{}"), timeout=10) as response:
        return response.read()


def test_urllib_model_call_is_counted_as_not_recorded(
    url: str, writer: CapsuleWriter, recorder: EventRecorder
) -> None:
    hook = UrllibHook(writer, "0" * 16, registry=_registry(url))
    hook.install()
    try:
        assert _post(url) == b'{"ok": true}'
    finally:
        hook.uninstall()
    assert recorder.drop_counts == {"model-calls.jsonl": 1}
    _post(url)  # uninstalled: nothing more is counted
    assert recorder.drop_counts == {"model-calls.jsonl": 1}


@pytest.mark.parametrize("case", ["get", "unknown host"])
def test_urllib_call_that_is_not_a_model_call_is_not_counted(
    case: str, url: str, writer: CapsuleWriter, recorder: EventRecorder
) -> None:
    registry = _registry(url) if case == "get" else UrlRegistry(patterns=[])
    hook = UrllibHook(writer, "0" * 16, registry=registry)
    hook.install()
    try:
        if case == "get":
            urllib.request.urlopen(url, timeout=10).close()
        else:
            _post(url.replace("/v1/chat/completions", "/jobs"))
    finally:
        hook.uninstall()
    assert recorder.drop_counts == {}


def test_urllib_is_hooked_by_install_all() -> None:
    from novafabric.capture.hooks import _BUILT_IN_HOOKS

    assert ("urllib.request", "novafabric.capture.hooks._urllib", "UrllibHook") in _BUILT_IN_HOOKS


def test_aiohttp_record_says_the_response_was_not_recorded(
    url: str, writer: CapsuleWriter, recorder: EventRecorder
) -> None:
    aiohttp = pytest.importorskip("aiohttp")

    async def call() -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json={"model": "m"}) as response:
                await response.read()

    hook = AiohttpHook(writer, "0" * 16, registry=_registry(url))
    hook.install()
    try:
        asyncio.run(call())
    finally:
        hook.uninstall()
    record = json.loads((writer.capsule_dir / "model-calls.jsonl").read_text())
    assert "aiohttp" in record["extensions"][RESPONSE_NOT_RECORDED_EXT]


def _capsule(tmp_path: Path, health: str | None) -> Path:
    if health is not None:
        (tmp_path / "capture-health.json").write_text(health)
    return tmp_path


_MANIFEST = {"command": ["python", "agent.py"]}


def test_a_dropped_model_call_makes_the_capsule_partial(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, json.dumps({"dropped_events": {"model-calls.jsonl": 2}}))
    summary = assess_capsule(capsule, _MANIFEST)
    assert summary.replayable == "partial"
    assert summary.strict_mocked == "start"
    assert [(r.code, r.count) for r in summary.reasons] == [("model_call_not_recorded", 2)]
    line = summary.one_line()
    assert "2 model calls not recorded" in line
    assert "serve every recorded call" not in line
    assert "--dry-run" not in line


@pytest.mark.parametrize(
    "health",
    [
        None,
        json.dumps({"dropped_events": {"network_events.jsonl": 3}}),
        json.dumps({"dropped_events": {"model-calls.jsonl": "x"}}),
    ],
)
def test_no_dropped_model_call_leaves_the_verdict_alone(
    tmp_path: Path, health: str | None
) -> None:
    assert assess_capsule(_capsule(tmp_path, health), _MANIFEST).replayable == "full"


@pytest.mark.parametrize("health", ["not json", "[]"])
def test_an_unreadable_health_file_does_not_read_as_nothing_dropped(
    tmp_path: Path, health: str
) -> None:
    summary = assess_capsule(_capsule(tmp_path, health), _MANIFEST)
    assert summary.replayable == "partial"
    assert [r.code for r in summary.reasons] == ["record_not_readable"]


def test_capture_does_not_call_a_urllib_run_fully_replayable(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole path: workload hook, hand-off, capture-health.json, summary line."""
    registry = tmp_path / "registry.yaml"
    registry.write_text(
        'schema_version: "0.1.0"\npatterns:\n'
        f'  - match: "{url.split("/")[2]}"\n    gen_ai_system: openai\n    transport: http\n'
    )
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(
        "import urllib.request\n"
        f"urllib.request.urlopen(urllib.request.Request({url!r}, b'{{}}'), timeout=10).close()\n"
    )
    result = CliRunner().invoke(app, [
        "capture", "--no-daemon", "--require-replayable",
        "--output-dir", str(tmp_path / "out"), sys.executable, str(agent),
    ])
    assert result.exit_code == REQUIRE_REPLAYABLE_EXIT, result.output
    assert "1 model call not recorded" in " ".join(result.output.split())
