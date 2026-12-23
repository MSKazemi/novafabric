"""Ways a model request could get past the refusal, each closed or reported.

* a client's own ``httpx`` transport that sends again underneath itself (an in-process app
  behind ``WSGITransport`` / ``ASGITransport`` / ``TestClient``, a ``MockTransport``
  handler, a transport that rewrites the URL);
* an intervention whose workload makes one call more than the capsule recorded;
* a library replay could not import when it started, imported by the workload later;
* dot segments in the path.

The oracle is the loopback server's own request log.
"""

from __future__ import annotations

import importlib
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay import _dispatcher
from novafabric.replay._contract import ReplayEventLog, read_events
from novafabric.replay._engine import _account_live_calls
from novafabric.replay._errors import ReplayDivergenceError
from novafabric.replay._unrecorded_model_call import model_api_path
from replay.test_live_model_calls_refused import Server

pytest.importorskip("openai")
pytest.importorskip("httpx")

runner = CliRunner()

# ── the workloads ────────────────────────────────────────────────────────────
# Literal source, with ``__URL__`` for the loopback server.

_SEND = """
import httpx


def send():
    httpx.post("__URL__/v1/messages", json={}, trust_env=False, timeout=30)

"""

_MOCK_TRANSPORT = """
def handler(request):
    send()
    return httpx.Response(200)


httpx.Client(transport=httpx.MockTransport(handler)).post("http://app.invalid/run")
"""

_WSGI = """
def app(environ, start_response):
    send()
    start_response("200 OK", [])
    return [b""]


httpx.Client(transport=httpx.WSGITransport(app=app)).post("http://app.invalid/run")
"""

_ASGI = """
import asyncio


async def app(scope, receive, respond):
    send()
    await respond({"type": "http.response.start", "status": 200, "headers": []})
    await respond({"type": "http.response.body", "body": b""})


async def main():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport) as client:
        await client.post("http://app.invalid/run")


asyncio.run(main())
"""

_TEST_CLIENT = """
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route
from starlette.testclient import TestClient


def run(request):
    send()
    return Response("")


TestClient(Starlette(routes=[Route("/run", run, methods=["POST"])])).post("/run")
"""

_REWRITE = """
class Rewrite(httpx.BaseTransport):
    def handle_request(self, request):
        sent = httpx.Request("POST", "__URL__/v1/messages", content=b"{}")
        return httpx.HTTPTransport().handle_request(sent)


httpx.Client(transport=Rewrite()).post("http://llm.invalid/logical", content=b"{}")
"""

#: One request, one transport underneath: it must be counted once, not twice.
_DELEGATE = """
class Delegate(httpx.BaseTransport):
    def handle_request(self, request):
        return httpx.HTTPTransport().handle_request(request)


httpx.Client(transport=Delegate()).post("__URL__/v1/messages", content=b"{}")
"""

TRANSPORTS = {
    "mock-transport": _SEND + _MOCK_TRANSPORT,
    "wsgi-transport": _SEND + _WSGI,
    "asgi-transport": _SEND + _ASGI,
    "test-client": _SEND + _TEST_CLIENT,
    "rewriting-transport": "import httpx\n" + _REWRITE,
    "delegating-transport": "import httpx\n" + _DELEGATE,
}

#: Every one resolves, on a server that normalises, to a model-API path.
_DOTS = """
import httpx
import requests
import urllib3

PATHS = [
    "/v1/chat/completions/.",
    "/v1/messages/x/..",
    "/v1/completions/%2e",
    "/v1/messages/x/%2E%2e",
]


def send(go):
    try:
        go()
    except Exception:
        pass


pool = urllib3.HTTPConnectionPool("127.0.0.1", __PORT__)
for path in PATHS:
    send(lambda: pool.urlopen("POST", path, body=b"{}"))
send(lambda: httpx.post("__URL__/v1/completions/%2e", content=b"{}", trust_env=False))
send(lambda: requests.post("__URL__/v1/completions/%2e", data=b"{}"))
"""

#: The first call fails at capture, so the second is made only once an intervention
#: has replaced the failure with a reply.
_ONE_MORE_CALL = """
import openai

client = openai.OpenAI(api_key="sk-" + "x", base_url="__URL__/v1", max_retries=0)
client.chat.completions.create(model="m", messages=[{"role": "user", "content": "one"}])
client.chat.completions.create(model="m", messages=[{"role": "user", "content": "two"}])
"""


@pytest.fixture
def server() -> Iterator[Server]:
    with Server() as running:
        yield running


@pytest.fixture(autouse=True)
def _direct(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "FORCE_COLOR", "COLORTERM", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "NOVAFABRIC_URL_REGISTRY",
        "NOVAFABRIC_REPLAY_LIVE_MODEL_CALLS",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


def _script(source: str, server: Server) -> str:
    port = server.url.rsplit(":", 1)[1]
    return source.replace("__URL__", server.url).replace("__PORT__", port)


def _replay(tmp_path: Path, source: str, *args: str) -> tuple[Any, dict[str, Any]]:
    """A mocked replay of a capsule that recorded no model call and runs *source*."""
    agent = tmp_path / "agent.py"
    agent.write_text(source, encoding="utf-8")
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({
        "schema_version": "0.1.0", "run_id": "run-x", "status": "success",
        "command": [sys.executable, str(agent)], "trace_ref": "trace.jsonl",
        "tool_calls_ref": "tool-calls.jsonl", "model_calls_ref": "model-calls.jsonl",
    }), encoding="utf-8")
    for name in ("trace.jsonl", "tool-calls.jsonl", "model-calls.jsonl"):
        (capsule / name).write_text("", encoding="utf-8")
    result = runner.invoke(
        app, ["replay", str(capsule), "-o", str(tmp_path / "out"), *args]
    )
    (path,) = (tmp_path / "out").glob("*/replay_result.yaml")
    return result, yaml.safe_load(path.read_text(encoding="utf-8"))


def _kinds(doc: dict[str, Any]) -> list[str]:
    return sorted({d["kind"] for d in doc["replay_contract"].get("divergences", [])})


# ── custom transports ────────────────────────────────────────────────────────


@pytest.mark.parametrize("shape", sorted(TRANSPORTS))
def test_a_strict_replay_sends_nothing_from_under_a_custom_transport(
    tmp_path: Path, server: Server, shape: str
) -> None:
    if shape == "test-client":
        pytest.importorskip("starlette")

    result, doc = _replay(tmp_path, _script(TRANSPORTS[shape], server))

    assert server.posts == [], result.output
    assert doc["status"] == "failure", result.output
    assert _kinds(doc) == ["unrecorded_model_call"]


@pytest.mark.parametrize("shape", sorted(TRANSPORTS))
def test_permissive_counts_one_send_from_under_a_custom_transport(
    tmp_path: Path, server: Server, shape: str
) -> None:
    if shape == "test-client":
        pytest.importorskip("starlette")

    result, doc = _replay(tmp_path, _script(TRANSPORTS[shape], server), "--permissive")

    assert server.posts == ["/v1/messages"], result.output
    assert doc["replay_contract"]["model_calls_live"] == 1, result.output
    assert _kinds(doc) == ["unrecorded_model_call"]


# ── dot segments ─────────────────────────────────────────────────────────────


def test_dot_segments_do_not_hide_a_model_path_from_a_strict_replay(
    tmp_path: Path, server: Server
) -> None:
    pytest.importorskip("requests")

    result, doc = _replay(tmp_path, _script(_DOTS, server))

    assert server.posts == [], result.output
    assert doc["status"] == "failure", result.output
    assert len(doc["replay_contract"]["divergences"]) == 6


@pytest.mark.parametrize(
    ("url", "path"),
    [
        ("http://h/v1/chat/completions/.", "/chat/completions"),
        ("http://h/v1/completions/%2e", "/completions"),
        ("http://h/v1/completions/%2E/", "/completions"),
        ("http://h/v1/messages/x/..", "/messages"),
        ("http://h/v1/messages/x/%2e%2e", "/messages"),
        ("http://h/v1/x/../responses", "/responses"),
        ("http://h/v1beta/models/g:generateContent/.", ":generateContent"),
        ("http://h/v1/messages/..", None),
        ("http://h/v1/messages/../files", None),
    ],
)
def test_the_path_rule_reads_a_path_as_resolved(url: str, path: str | None) -> None:
    assert model_api_path(url) == path


# ── an intervention with one call more than recorded ─────────────────────────


def test_an_intervention_refuses_a_call_the_capsule_has_no_answer_left_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: Server
) -> None:
    from novafabric.diagnose import attribute_failure, verify_hypothesis

    agent = tmp_path / "agent.py"
    agent.write_text(_script(_ONE_MORE_CALL, server), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    # The endpoint answers 400 at capture: the run fails after its first call.
    with monkeypatch.context() as patched:
        patched.setattr(
            server._server.RequestHandlerClass, "do_POST", _reject, raising=True
        )
        runner.invoke(
            app,
            ["capture", "--output-dir", str(tmp_path / "runs"), sys.executable, str(agent)],
        )
    (capsule,) = [p for p in (tmp_path / "runs").iterdir() if (p / "capsule.yaml").exists()]
    server.clear()

    verdict = verify_hypothesis(
        capsule, attribute_failure(capsule), replays_base_dir=tmp_path / "replays"
    )

    assert server.posts == []
    assert verdict.verdict.name == "INCONCLUSIVE", verdict.reason
    # The cleared call has no reply to serve: that is the reason given, and the refusal
    # it causes is counted below.
    assert "never reached the workload" in verdict.reason
    (result,) = (tmp_path / "replays").glob("*/replay_result.yaml")
    doc = yaml.safe_load(result.read_text(encoding="utf-8"))
    assert doc["status"] == "failure"
    assert doc["intervention"]["model_calls_refused"] == 1


def _reject(handler: Any) -> None:
    handler.rfile.read(int(handler.headers.get("content-length", 0)))
    body = json.dumps({"error": {"message": "rejected"}}).encode()
    handler.send_response(400)
    handler.send_header("content-type", "application/json")
    handler.send_header("content-length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


# ── a library that was not importable when replay started ────────────────────

_LATE = "nf_late_lib"


@pytest.fixture
def late_library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A stand-in for a hooked library in a directory that is not on ``sys.path`` yet."""
    package = tmp_path / "vendor" / _LATE
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "client.py").write_text(
        "class ClientSession:\n    async def _request(self, method, url):\n        return None\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        _dispatcher, "SERVED_AIOHTTP_SURFACE",
        (f"{_LATE}.client", "ClientSession", "_request"),
    )
    yield package.parent
    for name in [n for n in sys.modules if n.startswith("nf_late_")]:
        del sys.modules[name]


def _import_late(vendor: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(vendor))
    importlib.import_module(f"{_LATE}.client")


def test_a_library_that_arrives_after_the_hooks_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late_library: Path
) -> None:
    log = tmp_path / "events.jsonl"
    dispatcher = _dispatcher.MockModelDispatcher([], events=ReplayEventLog(log))
    dispatcher.install()
    try:
        with pytest.raises(ImportError):  # not there yet: an ordinary failed import
            importlib.import_module(_LATE)
        assert [e for e in read_events(log) if e.get("event") == "divergence"] == []
        with pytest.raises(ReplayDivergenceError, match="not importable when replay"):
            _import_late(late_library, monkeypatch)
        with pytest.raises(ReplayDivergenceError):  # still unhooked, so still refused
            importlib.import_module(f"{_LATE}.client")
    finally:
        dispatcher.uninstall()

    divergences = [e for e in read_events(log) if e.get("event") == "divergence"]
    assert {d["kind"] for d in divergences} == {"unhooked_library"}
    assert {d["policy"] for d in divergences} == {"fail"}
    importlib.import_module(f"{_LATE}.client")  # uninstall removes the watch


def test_a_library_that_failed_to_import_and_works_later_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late_library: Path
) -> None:
    """Present at startup but missing a dependency: the same unhooked library."""
    (late_library / _LATE / "client.py").write_text(
        "import nf_late_dependency\n\n\n"
        "class ClientSession:\n    async def _request(self, method, url):\n"
        "        return None\n",
        encoding="utf-8",
    )
    (late_library / _LATE / "__init__.py").write_text(
        f"import {_LATE}.client\n", encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(late_library))
    log = tmp_path / "events.jsonl"
    dispatcher = _dispatcher.MockModelDispatcher([], events=ReplayEventLog(log))
    dispatcher.install()
    try:
        with pytest.raises(ModuleNotFoundError):  # still broken: fails as it would
            importlib.import_module(_LATE)
        assert [e for e in read_events(log) if e.get("event") == "divergence"] == []
        (late_library / "nf_late_dependency.py").write_text("", encoding="utf-8")
        importlib.invalidate_caches()
        with pytest.raises(ReplayDivergenceError, match="not importable when replay"):
            importlib.import_module(_LATE)
    finally:
        dispatcher.uninstall()


def test_permissive_lets_a_late_library_in_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late_library: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    log = tmp_path / "events.jsonl"
    dispatcher = _dispatcher.MockModelDispatcher(
        [], divergence_policy="warn", events=ReplayEventLog(log)
    )
    dispatcher.install()
    try:
        _import_late(late_library, monkeypatch)
    finally:
        dispatcher.uninstall()

    (divergence,) = [e for e in read_events(log) if e.get("event") == "divergence"]
    assert divergence["kind"] == "unhooked_library" and divergence["policy"] == "warn"
    assert _LATE in capsys.readouterr().err


def test_an_unhooked_library_leaves_an_intervention_unobserved() -> None:
    meta: dict[str, Any] = {}
    refusal = _account_live_calls(meta, [
        {"event": "installed"},
        {"event": "divergence", "kind": "unhooked_library", "policy": "fail",
         "message": "m"},
    ])

    assert refusal is not None and refusal["type"] == "ReplayDivergence"
    assert meta["replay_observed"] is False
    assert meta["model_calls_refused"] == 0 and meta["model_calls_live"] == 0
