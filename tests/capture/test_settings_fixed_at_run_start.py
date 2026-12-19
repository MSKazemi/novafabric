"""The capture level and the wire-response switch are fixed when a run starts.

``NOVA_CAPTURE_LEVEL`` and ``NOVAFABRIC_CAPTURE_WIRE_RESPONSES`` belong to whoever
starts the capture. A workload that changes either while the run is live changes
nothing in that run's capsule. Code that captures without a run reads them as before.
"""

from __future__ import annotations

import asyncio
import base64
import gc
import json
import threading
import types
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novafabric.adapters._capsule import AdapterCapture, begin_capture
from novafabric.capture import record
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import install_all, install_all_deferred, uninstall_all
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.hooks._wire_body import recording_off_reason

LEVEL = "NOVA_CAPTURE_LEVEL"
WIRE = "NOVAFABRIC_CAPTURE_WIRE_RESPONSES"
RESPONSE = "io.novafabric.wire.response"
NOT_RECORDED = "io.novafabric.response_not_recorded"
BLOCKS = "io.novafabric.content_blocks"
RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
BODY = {"answer": "provider-said-this"}


class _Provider(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 -- http.server's name
        self.rfile.read(int(self.headers.get("content-length") or 0))
        payload = json.dumps(BODY).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVAFABRIC_CAPTURE_MEDIA", raising=False)
    for var in (LEVEL, WIRE, "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    registry = tmp_path / "url_registry.yaml"
    registry.write_text(
        'schema_version: "0.1.0"\npatterns:\n'
        "  - match: '^http://127\\.0\\.0\\.1:[0-9]+/mistral/'\n"
        "    match_kind: regex\n    gen_ai_system: mistral\n"
    )
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/mistral/v1/chat"
    server.shutdown()
    server.server_close()


def _writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path / "capsules")
    writer.open()
    return writer


@contextmanager
def _run(tmp_path: Path) -> Iterator[CapsuleWriter]:
    writer = _writer(tmp_path)
    token = install_all(writer=writer, parent_span_id="0" * 16)
    try:
        yield writer
        gc.collect()
    finally:
        uninstall_all(token)


def _lines(writer: CapsuleWriter, name: str = "model-calls.jsonl") -> list[dict[str, Any]]:
    path = writer.capsule_dir / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _set(monkeypatch: pytest.MonkeyPatch, name: str, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)


def _aiohttp(url: str) -> None:
    aiohttp = pytest.importorskip("aiohttp")

    async def call() -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json={"model": "m"}) as reply:
                assert await reply.json() == BODY

    asyncio.run(call())


def _httpx(url: str) -> None:
    httpx = pytest.importorskip("httpx")
    with httpx.Client() as client:
        assert client.post(url, json={"model": "m"}).json() == BODY


def _httpx_streamed(url: str) -> None:
    httpx = pytest.importorskip("httpx")
    with httpx.Client() as client, client.stream("POST", url, json={"model": "m"}) as reply:
        assert json.loads(reply.read()) == BODY


def _requests(url: str) -> None:
    requests = pytest.importorskip("requests")
    assert requests.post(url, json={"model": "m"}, timeout=10).json() == BODY


# ── aiohttp response bodies ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("at_start", "later", "stored"),
    [(None, "forensic", False), ("forensic", None, True), ("forensic", "standard", True)],
    ids=["raised", "unset", "lowered"],
)
def test_aiohttp_bodies_follow_the_level_the_run_started_with(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch,
    at_start: str | None, later: str | None, stored: bool,
) -> None:
    _set(monkeypatch, LEVEL, at_start)
    with _run(tmp_path) as writer:
        _set(monkeypatch, LEVEL, later)
        _aiohttp(url)

    (call,) = _lines(writer)
    assert (RESPONSE in call["extensions"]) is stored
    assert ("provider-said-this" in json.dumps(call)) is stored


# ── the wire-response switch ─────────────────────────────────────────────────


@pytest.mark.parametrize("send", [_httpx, _httpx_streamed, _requests, _aiohttp])
@pytest.mark.parametrize(
    ("at_start", "later", "stored"),
    [(None, "off", True), ("off", None, False), ("off", "on", False)],
    ids=["switched-off", "unset", "switched-on"],
)
def test_the_wire_switch_is_the_one_the_run_started_with(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch,
    send: Callable[[str], None], at_start: str | None, later: str | None, stored: bool,
) -> None:
    monkeypatch.setenv(LEVEL, "forensic")  # so that aiohttp records bodies at all
    _set(monkeypatch, WIRE, at_start)
    with _run(tmp_path) as writer:
        _set(monkeypatch, WIRE, later)
        send(url)

    (call,) = _lines(writer)
    assert (RESPONSE in call["extensions"]) is stored
    if not stored:
        assert call["extensions"][NOT_RECORDED] == f"wire response recording is off ({WIRE}=off)"


# ── Anthropic reply blocks ───────────────────────────────────────────────────


def _anthropic_reply(writer: CapsuleWriter, hook: AnthropicHook | None = None) -> dict[str, Any]:
    reply = types.SimpleNamespace(
        id="m", model="claude-x", stop_reason="end_turn",
        content=[types.SimpleNamespace(type="thinking", thinking="weigh it", signature="c2ln")],
        usage=types.SimpleNamespace(input_tokens=1, output_tokens=2),
    )
    hook = hook or AnthropicHook(writer=writer, parent_span_id="0" * 16)
    hook._intercept(lambda **kw: reply, model="claude-x", messages=[], max_tokens=5)
    return _lines(writer)[-1]


@pytest.mark.parametrize(
    ("at_start", "later", "stored"),
    [(None, "forensic", False), ("forensic", None, True)],
    ids=["raised", "unset"],
)
def test_anthropic_blocks_follow_the_level_of_the_run_not_of_the_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    at_start: str | None, later: str | None, stored: bool,
) -> None:
    """A deferred install builds the hook when the workload imports the SDK, mid-run."""
    _set(monkeypatch, LEVEL, at_start)
    writer = _writer(tmp_path)
    _set(monkeypatch, LEVEL, later)

    call = _anthropic_reply(writer)

    assert (BLOCKS in call["extensions"]) is stored


@pytest.mark.parametrize(
    ("at_start", "later", "stored"),
    [(None, "1", False), ("1", None, True)],
    ids=["raised", "unset"],
)
def test_media_bytes_follow_the_switch_the_run_started_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    at_start: str | None, later: str | None, stored: bool,
) -> None:
    _set(monkeypatch, "NOVAFABRIC_CAPTURE_MEDIA", at_start)
    writer = _writer(tmp_path)
    _set(monkeypatch, "NOVAFABRIC_CAPTURE_MEDIA", later)

    data = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()
    image = {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}
    writer.append_model_call({"gen_ai.request.messages": [{"role": "user", "content": [image]}]})

    blobs = [p for p in (writer.capsule_dir / "outputs").rglob("*") if p.is_file()]
    assert bool(blobs) is stored


# ── the other readers of the level ───────────────────────────────────────────


class _Document:
    page_content = "document-text"
    metadata: dict[str, Any] = {}


def _facade_payloads(writer: CapsuleWriter) -> str:
    """Run a declared tool and a failing retriever; return what the capsule holds."""

    @record.tool
    def lookup(query: str) -> str:
        return "tool-result-text"

    def broken(query: str) -> list[Any]:
        raise LookupError("message-quoting-the-query")

    lookup("tool-argument-text")
    with pytest.raises(LookupError):
        record.wrap_retriever(broken, vector_store="qdrant")("q")
    record.wrap_retriever(lambda q: [_Document()], vector_store="qdrant")("q")
    return "".join(
        path.read_text() for path in sorted(writer.capsule_dir.glob("*.jsonl"))
    )


_PAYLOADS = (
    "tool-argument-text", "tool-result-text", "message-quoting-the-query", "document-text",
)


@pytest.mark.parametrize(
    ("at_start", "later", "stored"),
    [(None, "forensic", False), ("forensic", None, True)],
    ids=["raised", "unset"],
)
def test_record_facade_payloads_follow_the_level_the_run_started_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    at_start: str | None, later: str | None, stored: bool,
) -> None:
    _set(monkeypatch, LEVEL, at_start)
    with _run(tmp_path) as writer:
        _set(monkeypatch, LEVEL, later)
        text = _facade_payloads(writer)

    assert {p: p in text for p in _PAYLOADS} == dict.fromkeys(_PAYLOADS, stored)


@pytest.mark.parametrize(
    ("at_start", "later", "stored"),
    [(None, "forensic", False), ("forensic", None, True)],
    ids=["raised", "unset"],
)
def test_an_adapter_error_message_follows_the_level_the_run_started_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    at_start: str | None, later: str | None, stored: bool,
) -> None:
    _set(monkeypatch, LEVEL, at_start)
    cap = begin_capture(framework="probe", run_name="r", data_dir=tmp_path)
    assert isinstance(cap, AdapterCapture)
    try:
        _set(monkeypatch, LEVEL, later)
        cap.fail(RuntimeError("message-quoting-the-prompt"))
        assert cap.error is not None
        assert (cap.error["message"] == "message-quoting-the-prompt") is stored
    finally:
        cap.finish()


def test_a_thread_outside_every_scope_reads_the_process_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deferred (``--fast-emit``) layer binds no scope at all."""
    writer = _writer(tmp_path)
    install_all_deferred(writer=writer, parent_span_id="0" * 16)
    try:
        monkeypatch.setenv(LEVEL, "forensic")
        monkeypatch.setenv(WIRE, "off")
        seen: list[tuple[bool, str | None]] = []
        thread = threading.Thread(
            target=lambda: seen.append((record._payloads_enabled(), recording_off_reason()))
        )
        thread.start()
        thread.join()
    finally:
        uninstall_all()

    assert seen == [(False, None)]


def test_without_a_run_the_variables_are_read_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (record._payloads_enabled(), recording_off_reason()) == (False, None)
    monkeypatch.setenv(LEVEL, "forensic")
    monkeypatch.setenv(WIRE, "off")

    assert record._payloads_enabled() is True
    assert recording_off_reason() == f"wire response recording is off ({WIRE}=off)"
