"""No model-call content is stored by a minimized run, whichever client made the call.

Each client talks to a local fake provider: the Anthropic, Ollama and Bedrock
SDKs, each wire library the hooks patch (``aiohttp`` at the ``forensic`` capture
level, the one that keeps its response bodies) and ``nova api-proxy``. The same
calls through a writer with no policy do store the markers, so their absence
under the policy is not a capture that never saw them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from novafabric.capture._content_policy import RunContentPolicy, resolve_run_content_policy
from novafabric.capture._content_projection import CONTENT_EXT
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.content_digest import load_or_create_digest_key
from novafabric.capture.hooks import install_all, uninstall_all
from novafabric.capture.spool_sink import emit_call_events_from_capsule
from novafabric.proxy.api_proxy import ApiProxy

RUN_ID = "01HXTEST000000000000000000"
SPAN = "aabbccddeeff0011"

SYSTEM = "canary-system-R4T8LM"
PROMPT = "canary-prompt-J2W6QK"
REPLY = "canary-reply-V9C3NB"
ARGUMENT = "canary-argument-D5H1XZ"
ERROR = "canary-error-P7G4FS"
SECRET = "sk-ant-api03-" + "Ab1_" * 10
CANARIES = (SYSTEM, PROMPT, REPLY, ARGUMENT, ERROR, SECRET)

ASKED = f"{PROMPT} {SECRET}"
MESSAGES = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": ASKED}]


# ── the fake providers ───────────────────────────────────────────────────────


def _answer(path: str) -> dict[str, Any]:
    if path.endswith("/v1/messages"):
        return {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "m",
            "content": [{"type": "text", "text": REPLY},
                        {"type": "tool_use", "id": "toolu_1", "name": "f",
                         "input": {"q": ARGUMENT}}],
            "stop_reason": "tool_use", "usage": {"input_tokens": 1, "output_tokens": 2},
        }
    if path.endswith("/api/chat"):
        return {
            "model": "m", "created_at": "2026-01-01T00:00:00Z", "done": True,
            "done_reason": "stop", "prompt_eval_count": 1, "eval_count": 2,
            "message": {"role": "assistant", "content": REPLY, "tool_calls": [
                {"function": {"name": "f", "arguments": {"q": ARGUMENT}}}]},
        }
    if path.endswith("/converse"):
        return {
            "output": {"message": {"role": "assistant", "content": [
                {"text": REPLY},
                {"toolUse": {"toolUseId": "t1", "name": "f", "input": {"q": ARGUMENT}}},
            ]}},
            "stopReason": "tool_use",
            "usage": {"inputTokens": 1, "outputTokens": 2, "totalTokens": 3},
            "metrics": {"latencyMs": 1},
        }
    return {
        "id": "c1", "object": "chat.completion", "created": 1, "model": "m",
        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": REPLY, "tool_calls": [{
                "id": "call_1", "type": "function",
                "function": {"name": "f", "arguments": json.dumps({"q": ARGUMENT})}}]}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
    }


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802 -- http.server API
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        body = json.loads(raw or b"{}")
        status, payload = 200, _answer(self.path)
        if body.get("model") == "fail" or "/model/fail/" in self.path:
            status = 400
            payload = {
                "type": "error", "message": ERROR,
                "error": {"type": "invalid_request_error", "message": ERROR},
            }
            if self.path.endswith("/api/chat"):
                payload = {"error": ERROR}
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        if status == 400 and "/model/" in self.path:
            self.send_header("x-amzn-ErrorType", "ValidationException")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address = f"127.0.0.1:{server.server_address[1]}"
    registry = tmp_path / "url_registry.yaml"
    registry.write_text(json.dumps({"schema_version": "0.1.0", "patterns": [
        {"match": f"{address}{path}", "gen_ai_system": system, "transport": "http"}
        for path, system in (
            ("/v1/messages", "anthropic"), ("/v1/chat/completions", "openai"),
            ("/api/chat", "ollama"), ("/model/", "aws.bedrock"),
        )
    ]}))
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))
    yield f"http://{address}"
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def _clean_hooks(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    uninstall_all()
    yield
    uninstall_all()


# ── the clients, each with one answered and one refused call ─────────────────


def _body(model: str) -> dict[str, Any]:
    return {"model": model, "messages": MESSAGES}


def _anthropic(base: str) -> None:
    anthropic = pytest.importorskip("anthropic")
    client = anthropic.Anthropic(api_key="sk-test", base_url=base, max_retries=0)
    request = {"max_tokens": 8, "system": SYSTEM, "messages": [MESSAGES[1]]}
    client.messages.create(model="m", **request)
    with pytest.raises(anthropic.BadRequestError):
        client.messages.create(model="fail", **request)


def _ollama(base: str) -> None:
    ollama = pytest.importorskip("ollama")
    client = ollama.Client(host=base)
    client.chat(model="m", messages=MESSAGES)
    with pytest.raises(ollama.ResponseError):
        client.chat(model="fail", messages=MESSAGES)


def _bedrock(base: str) -> None:
    boto3 = pytest.importorskip("boto3")
    from botocore.config import Config
    from botocore.exceptions import ClientError

    client = boto3.client(
        "bedrock-runtime", region_name="us-east-1", endpoint_url=base,
        aws_access_key_id="test", aws_secret_access_key="test",
        config=Config(retries={"total_max_attempts": 1}),
    )
    request = {
        "system": [{"text": SYSTEM}],
        "messages": [{"role": "user", "content": [{"text": ASKED}]}],
    }
    client.converse(modelId="m", **request)
    with pytest.raises(ClientError):
        client.converse(modelId="fail", **request)


def _httpx(base: str) -> None:
    httpx = pytest.importorskip("httpx")
    for model in ("m", "fail"):
        httpx.post(f"{base}/v1/chat/completions", json=_body(model))


def _requests(base: str) -> None:
    requests = pytest.importorskip("requests")
    for model in ("m", "fail"):
        requests.post(f"{base}/v1/chat/completions", json=_body(model), timeout=10)


def _urllib3(base: str) -> None:
    urllib3 = pytest.importorskip("urllib3")
    pool = urllib3.PoolManager()
    for model in ("m", "fail"):
        pool.request(
            "POST", f"{base}/v1/chat/completions", body=json.dumps(_body(model)).encode(),
            headers={"content-type": "application/json"},
        )


def _aiohttp(base: str) -> None:
    aiohttp = pytest.importorskip("aiohttp")

    async def calls() -> None:
        async with aiohttp.ClientSession() as session:
            for model in ("m", "fail"):
                async with session.post(f"{base}/v1/chat/completions", json=_body(model)) as reply:
                    await reply.read()

    asyncio.run(calls())


def _urllib(base: str) -> None:
    for model in ("m", "fail"):
        request = urllib.request.Request(
            f"{base}/v1/chat/completions", data=json.dumps(_body(model)).encode()
        )
        try:
            urllib.request.urlopen(request, timeout=10).read()
        except urllib.error.HTTPError:
            assert model == "fail"


CLIENTS: dict[str, Callable[[str], None]] = {
    "anthropic-sdk": _anthropic,
    "ollama-sdk": _ollama,
    "bedrock-boto3": _bedrock,
    "httpx": _httpx,
    "requests": _requests,
    "urllib3": _urllib3,
    "aiohttp": _aiohttp,
}


# ── running and searching ────────────────────────────────────────────────────


@pytest.fixture
def policy(tmp_path: Path) -> RunContentPolicy:
    load_or_create_digest_key(tmp_path / "keyhome")
    return resolve_run_content_policy(preview=True, level="standard", key_dir=tmp_path / "keyhome")


def _writer(base_dir: Path, policy: RunContentPolicy | None) -> CapsuleWriter:
    kwargs = {} if policy is None else {"content_policy": policy}
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=base_dir, **kwargs)
    writer.open()
    return writer


def _capture(base_dir: Path, policy: RunContentPolicy | None, call: Callable[[], None]) -> Path:
    writer = _writer(base_dir, policy)
    token = install_all(writer, SPAN)
    try:
        call()
    finally:
        uninstall_all(token)
    return writer.capsule_dir


def _records(capsule: Path) -> list[dict[str, Any]]:
    text = (capsule / "model-calls.jsonl").read_text()
    return [json.loads(line) for line in text.splitlines() if line]


def _found(blob: bytes) -> list[str]:
    return [c for c in CANARIES if c.encode() in blob]


def _capsule_bytes(capsule: Path) -> bytes:
    return b"\n".join(
        p.read_bytes() for p in sorted(capsule.rglob("*")) if p.is_file() and not p.is_symlink()
    )


class _SpoolSink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def emit_event(self, **kwargs: Any) -> None:
        self.events.append(kwargs)


def _assert_nothing_stored(capsule: Path, caplog: pytest.LogCaptureFixture) -> None:
    assert _found(_capsule_bytes(capsule)) == []
    sink = _SpoolSink()
    emit_call_events_from_capsule(sink, capsule, run_id="r", agent_id="a")  # type: ignore[arg-type]
    assert sink.events, "spool re-emission saw the calls"
    assert _found(json.dumps(sink.events).encode()) == []
    logged = "\n".join(
        f"{r.getMessage()} {r.__dict__!r}"
        for r in caplog.records if r.name.startswith("novafabric")
    )
    assert _found(logged.encode()) == []
    for record in _records(capsule):
        block = record["extensions"][CONTENT_EXT]
        assert block["content_stored"] is False and "omitted" not in block


@pytest.mark.parametrize("client", CLIENTS)
def test_a_minimized_run_stores_no_content_from_any_client(
    tmp_path: Path, base: str, policy: RunContentPolicy,
    caplog: pytest.LogCaptureFixture, client: str,
) -> None:
    stored = _capture(tmp_path / "stored", None, lambda: CLIENTS[client](base))
    # A direct urllib3 call records its request only; every other client keeps the reply too.
    expected = {PROMPT} if client == "urllib3" else {PROMPT, REPLY}
    assert expected <= set(_found(_capsule_bytes(stored))), "the control saw the content"

    with caplog.at_level(logging.DEBUG, logger="novafabric"):
        capsule = _capture(tmp_path / "minimized", policy, lambda: CLIENTS[client](base))

    assert len(_records(capsule)) == len(_records(stored))
    _assert_nothing_stored(capsule, caplog)


@pytest.mark.parametrize("minimized", [False, True], ids=["default", "minimized"])
def test_urllib_calls_are_recorded_without_content(
    tmp_path: Path, base: str, policy: RunContentPolicy, monkeypatch: pytest.MonkeyPatch,
    minimized: bool,
) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)

    capsule = _capture(tmp_path, policy if minimized else None, lambda: _urllib(base))

    records = _records(capsule)
    assert len(records) == 2
    assert _found(_capsule_bytes(capsule)) == []
    for record in records:
        assert record["extensions"][CONTENT_EXT]["content_stored"] is False


@pytest.mark.parametrize(
    ("upstream", "path"),
    [("https://api.anthropic.com", "/v1/messages"),
     ("https://api.openai.com", "/v1/chat/completions")],
    ids=["anthropic", "openai"],
)
def test_a_minimized_api_proxy_run_stores_no_content(
    tmp_path: Path, policy: RunContentPolicy, caplog: pytest.LogCaptureFixture,
    upstream: str, path: str,
) -> None:
    def relay(writer: CapsuleWriter) -> None:
        proxy = ApiProxy(
            listen_host="127.0.0.1", listen_port=0, upstream_url=upstream,
            writer=writer, parent_span_id=SPAN,
        )
        answers = (
            (200, _answer(path)),
            (400, {"error": {"type": "invalid_request_error", "message": ERROR}}),
        )
        for status, payload in answers:
            response = MagicMock(
                status_code=status, content=json.dumps(payload).encode(),
                headers={"content-type": "application/json"},
            )
            with patch("httpx.Client.post", return_value=response):
                proxy.serve_one_request_for_test(
                    method="POST", path=path, headers={},
                    body=json.dumps(_body("m")).encode(),
                )

    stored = _writer(tmp_path / "stored", None)
    relay(stored)
    assert {PROMPT, REPLY} <= set(_found(_capsule_bytes(stored.capsule_dir)))

    with caplog.at_level(logging.DEBUG, logger="novafabric"):
        writer = _writer(tmp_path / "minimized", policy)
        relay(writer)

    assert len(_records(writer.capsule_dir)) == 2
    _assert_nothing_stored(writer.capsule_dir, caplog)


# ── with no content policy, the default, the level does not remove content ────

#: Every value ``NOVA_CAPTURE_LEVEL`` can take, plus unset and an unknown value.
LEVELS: tuple[str | None, ...] = (None, "minimal", "standard", "forensic", "air_gapped", "bogus")


def _set_level(monkeypatch: pytest.MonkeyPatch, level: str | None) -> None:
    if level is None:
        monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    else:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("client", CLIENTS)
def test_the_default_stores_content_from_every_client(
    tmp_path: Path, base: str, monkeypatch: pytest.MonkeyPatch, client: str, level: str | None
) -> None:
    _set_level(monkeypatch, level)

    capsule = _capture(tmp_path, None, lambda: CLIENTS[client](base))

    # A direct urllib3 call records its request only, and aiohttp keeps the reply only
    # when the run started at ``forensic``. Everything else does not depend on the level.
    replies = client != "urllib3" and (client != "aiohttp" or level == "forensic")
    found = set(_found(_capsule_bytes(capsule)))
    assert PROMPT in found
    assert (REPLY in found) is replies


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize(
    ("upstream", "path"),
    [("https://api.anthropic.com", "/v1/messages"),
     ("https://api.openai.com", "/v1/chat/completions")],
    ids=["anthropic", "openai"],
)
def test_the_default_api_proxy_run_stores_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, upstream: str, path: str, level: str | None
) -> None:
    _set_level(monkeypatch, level)
    writer = _writer(tmp_path, None)
    proxy = ApiProxy(
        listen_host="127.0.0.1", listen_port=0, upstream_url=upstream,
        writer=writer, parent_span_id=SPAN,
    )
    response = MagicMock(
        status_code=200, content=json.dumps(_answer(path)).encode(),
        headers={"content-type": "application/json"},
    )

    with patch("httpx.Client.post", return_value=response):
        proxy.serve_one_request_for_test(
            method="POST", path=path, headers={}, body=json.dumps(_body("m")).encode()
        )

    assert {PROMPT, REPLY} <= set(_found(_capsule_bytes(writer.capsule_dir)))
