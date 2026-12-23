"""A replay that promises no live model call refuses one before it is sent.

The endpoint here is one no capture hook recognises (a host the URL registry does not
list, reached without an SDK), so the capsule records nothing about it. Before this rule
a mocked replay sent such a request, and on loopback still ended ``success``.

The oracle is the server's own request log. It runs in the test process, so what reached
it does not depend on anything the replay reports. A ``GET`` per client is the positive
control: it runs no model, so it does arrive, which shows the server and the client work
when the model requests are refused.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import pytest
import yaml
from _mocked_replay_agent import openai_body
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay._unrecorded_model_call import model_api_path

pytest.importorskip("openai")
pytest.importorskip("httpx")

runner = CliRunner()

PATHS = [
    "/v1/chat/completions",
    "/v1/completions",
    "/v1/responses",
    "/v1/embeddings",
    "/v1/messages",
    "/v1beta/models/m:generateContent",
    "/v1beta/models/m:streamGenerateContent?alt=sse",
    "/api/chat",  # Ollama
    "/api/generate",
    "/v2/chat",  # Cohere
    "/model/m/converse",  # AWS Bedrock runtime
    "/model/m/converse-stream",
    "/model/m/invoke",
    "/model/m/invoke-with-response-stream",
    "/model/m/invoke-with-bidirectional-stream",
]

#: ``openai-embeddings`` is an SDK surface replay does not patch: it reaches the transport.
CLIENTS = ["httpx", "httpx-async", "requests", "urllib3", "aiohttp", "openai-embeddings"]

AGENT = r'''
import asyncio, json, os

BASE = os.environ["LM_BASE"]
RECORDED = os.environ.get("LM_RECORDED", "")
PATHS = json.loads(os.environ["LM_PATHS"])
PROXY = os.environ.get("HTTP_PROXY", "")
BODY = {"model": "m", "input": "x"}
outcomes = []


def note(client, path, send):
    try:
        outcomes.append([client, path, "sent", send()])
    except Exception as exc:
        outcomes.append([client, path, "raised", type(exc).__name__])


def send(client, method, url):
    body = BODY if method == "POST" else None
    if client == "httpx":
        import httpx
        return httpx.request(method, url, json=body, timeout=30).status_code
    if client == "httpx-async":
        import httpx

        async def go():
            async with httpx.AsyncClient(timeout=30) as c:
                return (await c.request(method, url, json=body)).status_code

        return asyncio.run(go())
    if client == "requests":
        import requests
        return requests.request(method, url, json=body, timeout=30).status_code
    if client == "urllib3":
        import urllib3
        pool = urllib3.ProxyManager(PROXY) if PROXY else urllib3.PoolManager()
        data = None if body is None else json.dumps(body)
        return pool.request(method, url, body=data, retries=False, timeout=30).status
    import aiohttp

    async def go():
        async with aiohttp.ClientSession(trust_env=True) as session:
            async with session.request(method, url, json=body) as response:
                await response.read()
                return response.status

    return asyncio.run(go())


if RECORDED:
    import openai
    recorded = openai.OpenAI(api_key="sk-test-not-a-key", base_url=RECORDED + "/v1",
                             max_retries=0)
    print(recorded.chat.completions.create(
        model="m", messages=[{"role": "user", "content": "q"}]).choices[0].message.content)
    # An SDK surface mocked replay does not serve.
    note("openai-legacy", "/v1/completions",
         lambda: recorded.completions.create(model="m", prompt="p").object)

for client in json.loads(os.environ["LM_CLIENTS"]):
    if client == "openai-embeddings":
        import openai
        sdk = openai.OpenAI(api_key="sk-test-not-a-key", base_url=BASE + "/v1", max_retries=0)
        note(client, "/v1/embeddings",
             lambda: sdk.embeddings.with_raw_response.create(model="m", input="x").status_code)
        continue
    note(client, "control", lambda: send(client, "GET", BASE + "/healthz"))
    for path in PATHS:
        note(client, path, lambda: send(client, "POST", BASE + path))

with open(os.environ["LM_OUT"], "w") as fh:
    json.dump(outcomes, fh)
'''


class Server:
    """A loopback model server: what reached it, by method."""

    def __init__(self) -> None:
        self.posts: list[str] = []
        self.gets: list[str] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                data = json.dumps(openai_body(content="recorded", rid="r1")).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("content-length", 0)))
                server.posts.append(urlsplit(self.path).path)
                self._answer()

            def do_GET(self) -> None:  # noqa: N802
                server.gets.append(urlsplit(self.path).path)
                self._answer()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def clear(self) -> None:
        self.posts.clear()
        self.gets.clear()

    def __enter__(self) -> Server:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def unknown() -> Iterator[Server]:
    """The endpoint no hook recognises: the capsule holds nothing about it."""
    with Server() as server:
        yield server


@pytest.fixture
def recorded() -> Iterator[Server]:
    """An ``openai`` SDK endpoint: its chat calls are recorded and served."""
    with Server() as server:
        yield server


def _clients() -> list[str]:
    missing = {name for name in ("requests", "urllib3", "aiohttp") if _absent(name)}
    return [c for c in CLIENTS if c not in missing]


def _absent(name: str) -> bool:
    try:
        __import__(name)
    except ImportError:
        return True
    return False


def _model_attempts() -> list[str]:
    """The path of every model request the workload makes to the unknown endpoint."""
    paths = [urlsplit(p).path for p in PATHS]
    posts: list[str] = []
    for client in _clients():
        posts += ["/v1/embeddings"] if client == "openai-embeddings" else paths
    return sorted(posts)


def _controls() -> int:
    return len([c for c in _clients() if c != "openai-embeddings"])


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var in (
        "FORCE_COLOR", "COLORTERM", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "NOVAFABRIC_URL_REGISTRY",
        "NOVAFABRIC_REPLAY_LIVE_MODEL_CALLS", "OLLAMA_HOST", "OLLAMA_BASE_URL",
        "AWS_ENDPOINT_URL_BEDROCK_RUNTIME", "AWS_ENDPOINT_URL_BEDROCK",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("LM_PATHS", json.dumps(PATHS))
    monkeypatch.setenv("LM_CLIENTS", json.dumps(_clients()))
    monkeypatch.setenv("LM_OUT", str(tmp_path / "outcomes.json"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "agent.py").write_text(AGENT, encoding="utf-8")
    return tmp_path


def _capture(
    work: Path, monkeypatch: pytest.MonkeyPatch, unknown: Server,
    *, recorded: Server | None = None, proxied: bool = False,
) -> Path:
    if proxied:
        # A remote host behind a proxy on this machine: every connect is to loopback.
        monkeypatch.setenv("HTTP_PROXY", unknown.url)
        monkeypatch.setenv("http_proxy", unknown.url)
        monkeypatch.setenv("LM_BASE", "http://provider.invalid")
    else:
        monkeypatch.setenv("LM_BASE", unknown.url)
    if recorded is not None:
        monkeypatch.setenv("LM_RECORDED", recorded.url)
    result = runner.invoke(
        app,
        ["capture", "--output-dir", str(work / "runs"), sys.executable, str(work / "agent.py")],
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in (work / "runs").iterdir() if (p / "capsule.yaml").exists()]
    # At capture every request is sent: the workload really makes them.
    assert sorted(unknown.posts) == _model_attempts(), _outcomes(work)
    assert len(unknown.gets) == _controls()
    records = (capsule / "model-calls.jsonl").read_text().splitlines()
    assert len([r for r in records if r.strip()]) == (1 if recorded is not None else 0)
    unknown.clear()
    if recorded is not None:
        recorded.clear()
    (work / "outcomes.json").unlink()
    return capsule


def _outcomes(work: Path) -> list[list[Any]]:
    path = work / "outcomes.json"
    return json.loads(path.read_text()) if path.exists() else []


def _replay(work: Path, capsule: Path, *args: str) -> tuple[Any, dict[str, Any]]:
    into = work / "replays"
    result = runner.invoke(app, ["replay", str(capsule), "-o", str(into), *args])
    (replay_dir,) = list(into.iterdir())
    return result, yaml.safe_load((replay_dir / "replay_result.yaml").read_text())


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize(
    ("flags", "proxied", "code"),
    [
        ([], False, 1),
        ([], True, 1),
        (["--require-faithful"], False, 4),
        (["--refuse-undeclared"], False, 1),
        (["--allow-request-changes"], False, 1),
    ],
    ids=["default", "default-proxy", "require-faithful", "refuse-undeclared",
         "allow-request-changes"],
)
def test_a_strict_replay_sends_no_model_request(
    work: Path, monkeypatch: pytest.MonkeyPatch, unknown: Server,
    flags: list[str], proxied: bool, code: int,
) -> None:
    capsule = _capture(work, monkeypatch, unknown, proxied=proxied)
    result, doc = _replay(work, capsule, *flags)

    assert unknown.posts == [], "a model request left a strict replay"
    assert len(unknown.gets) == _controls(), _outcomes(work)  # positive control
    outcomes = _outcomes(work)
    assert [o for o in outcomes if o[1] != "control" and o[2] == "sent"] == []
    assert result.exit_code == code, result.output
    assert doc["status"] == "failure"
    contract = doc["replay_contract"]
    assert contract["model_calls_live"] == 0
    assert {d["kind"] for d in contract["divergences"]} == {"unrecorded_model_call"}
    assert "--permissive" in contract["divergences"][0]["message"]
    assert doc["fidelity"]["verdict"] != "faithful"


def test_permissive_sends_prints_and_records_each_model_request(
    work: Path, monkeypatch: pytest.MonkeyPatch, unknown: Server
) -> None:
    capsule = _capture(work, monkeypatch, unknown)
    result, doc = _replay(work, capsule, "--permissive")

    assert sorted(unknown.posts) == _model_attempts(), _outcomes(work)
    assert result.exit_code == 0, result.output
    assert doc["status"] == "success"
    contract = doc["replay_contract"]
    assert contract["model_calls_live"] == len(_model_attempts())
    assert {d["kind"] for d in contract["divergences"]} == {"unrecorded_model_call"}
    host = urlsplit(unknown.url).netloc
    assert host in contract["divergences"][0]["message"]
    assert "sent live" in _flat(result.output)
    assert host in _flat(result.output).replace(" ", "")


def _intervention_args(work: Path) -> list[str]:
    spec = work / "spec.yaml"
    spec.write_text(yaml.dump({
        "target": {"stream": "model-calls", "event_index": 0},
        "replace_model_response": "changed",
    }), encoding="utf-8")
    return ["--mode", "intervention", "--intervention-file", str(spec)]


def test_an_intervention_sends_no_model_request(
    work: Path, monkeypatch: pytest.MonkeyPatch, unknown: Server, recorded: Server
) -> None:
    capsule = _capture(work, monkeypatch, unknown, recorded=recorded)
    result, doc = _replay(work, capsule, *_intervention_args(work))

    assert unknown.posts == [], "a model request left an intervention replay"
    assert recorded.posts == [], "an unserved SDK surface reached its server"
    assert len(unknown.gets) == _controls(), _outcomes(work)
    assert result.exit_code == 1, result.output
    assert doc["status"] == "failure"
    assert doc["error"]["type"] == "ReplayDivergence"
    intervention = doc["intervention"]
    assert intervention["model_calls_live"] == 0
    assert intervention["model_calls_refused"] == len(_model_attempts()) + 1
    assert intervention["replay_observed"] is True
    assert "refused" in _flat(result.output)


def test_an_intervention_with_permissive_sends_and_says_so(
    work: Path, monkeypatch: pytest.MonkeyPatch, unknown: Server, recorded: Server
) -> None:
    capsule = _capture(work, monkeypatch, unknown, recorded=recorded)
    result, doc = _replay(work, capsule, *_intervention_args(work), "--permissive")

    assert sorted(unknown.posts) == _model_attempts(), _outcomes(work)
    assert recorded.posts == ["/v1/completions"]  # the recorded chat call is still served
    assert result.exit_code == 0, result.output
    assert doc["intervention"]["model_calls_live"] == len(_model_attempts()) + 1
    assert doc["intervention"]["model_calls_refused"] == 0
    assert "sent live" in _flat(result.output)


# ── diagnose: a verdict never rests on a model call that was not replayed ────

_POST_AND_EXIT_ZERO = """
import httpx
try:
    httpx.post({url!r}, json={{"messages": []}})
except Exception:
    pass
"""


def _failed_capsule(work: Path, script: str) -> Path:
    agent = work / "flip.py"
    agent.write_text(script, encoding="utf-8")
    capsule = work / "run-flip"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.dump({
        "schema_version": "0.1.0", "run_id": "run-flip", "status": "failure",
        "command": [sys.executable, str(agent)],
        "trace_ref": "trace.jsonl", "tool_calls_ref": "tool-calls.jsonl",
        "model_calls_ref": "model-calls.jsonl",
        "error": {"type": "ModelError", "message": "model call rejected"},
    }))
    (capsule / "trace.jsonl").write_text("")
    (capsule / "tool-calls.jsonl").write_text("")
    (capsule / "model-calls.jsonl").write_text(json.dumps(
        {"span_id": "m1", "model": "m", "status": "error", "error": "model call rejected"}
    ) + "\n")
    return capsule


@pytest.fixture
def delivered(monkeypatch: pytest.MonkeyPatch) -> None:
    """These capsules' scripts read the replay queue file in place of a model call, and
    replay queues none of their records. State the delivery they stand in for; what
    replay really delivers is tested in ``diagnose/test_intervene_failed_call.py``."""
    monkeypatch.setattr(
        "novafabric.replay._engine.undelivered_note", lambda *args: None
    )


@pytest.mark.usefixtures("delivered")
def test_diagnose_does_not_confirm_over_a_refused_model_call(
    work: Path, unknown: Server
) -> None:
    from novafabric.diagnose import Verdict, attribute_failure, verify_hypothesis

    capsule = _failed_capsule(
        work, _POST_AND_EXIT_ZERO.format(url=f"{unknown.url}/v1/chat/completions")
    )
    verdict = verify_hypothesis(
        capsule, attribute_failure(capsule), replays_base_dir=work / "replays"
    )

    assert unknown.posts == []
    assert verdict.verdict is Verdict.INCONCLUSIVE, verdict.reason
    assert "refused" in verdict.reason


@pytest.mark.parametrize(
    ("meta", "expected", "word"),
    [
        ({"model_calls_live": 1, "model_calls_refused": 0, "replay_observed": True},
         "INCONCLUSIVE", "live"),
        ({"model_calls_live": 0, "model_calls_refused": 0, "replay_observed": False},
         "INCONCLUSIVE", "observed"),
        ({}, "INCONCLUSIVE", "observed"),
        ({"model_calls_live": 0, "model_calls_refused": 0, "replay_observed": True,
          "network_connection_observed": True}, "INCONCLUSIVE", "network connection"),
        ({"model_calls_live": 0, "model_calls_refused": 0, "replay_observed": True,
          "child_process_unobserved": True}, "INCONCLUSIVE", "child process"),
        ({"model_calls_live": 0, "model_calls_refused": 0, "replay_observed": True},
         "CONFIRMED", "flipped"),
    ],
)
def test_diagnose_confirms_only_an_observed_replay_with_no_live_call(
    work: Path, monkeypatch: pytest.MonkeyPatch,
    meta: dict[str, Any], expected: str, word: str,
) -> None:
    from novafabric.diagnose import attribute_failure, verify_hypothesis
    from novafabric.replay import _engine
    from novafabric.replay._result import ReplayResult

    def _ran(self: Any) -> ReplayResult:
        return ReplayResult(
            replay_id="r1", replay_of_run_id="run-flip", mode="intervention",
            status="success", start_time="2026-01-01T00:00:00Z",
            end_time="2026-01-01T00:00:01Z", duration_ms=1, policy_flags_used=[],
            env_warnings=[], exit_code=0, intervention=dict(meta),
        )

    monkeypatch.setattr(_engine.ReplayEngine, "run", _ran)
    capsule = _failed_capsule(work, "")
    verdict = verify_hypothesis(
        capsule, attribute_failure(capsule), replays_base_dir=work / "replays"
    )

    assert verdict.verdict.name == expected, verdict.reason
    assert word in verdict.reason


#: A tool, not a model call: a ``GET`` is never refused, so it really connects.
_TOOL_CONNECTS = """
import urllib.request
urllib.request.urlopen({url!r}, timeout=30).read()
"""

#: A tool that runs another program, whose connections replay cannot see.
_TOOL_STARTS_A_PROGRAM = """
import subprocess
subprocess.run(["sh", "-c", ":"], check=True)
"""


@pytest.mark.parametrize(
    ("script", "flag", "word", "gets"),
    [
        (_TOOL_CONNECTS, "network_connection_observed", "network connection", 1),
        (_TOOL_STARTS_A_PROGRAM, "child_process_unobserved", "child process", 0),
    ],
    ids=["connection", "unobserved-child"],
)
@pytest.mark.usefixtures("delivered")
def test_diagnose_does_not_confirm_when_a_tool_may_have_reached_a_live_service(
    work: Path, unknown: Server, script: str, flag: str, word: str, gets: int
) -> None:
    from novafabric.diagnose import Verdict, attribute_failure, verify_hypothesis

    capsule = _failed_capsule(work, script.replace("{url!r}", repr(f"{unknown.url}/state")))
    verdict = verify_hypothesis(
        capsule, attribute_failure(capsule), replays_base_dir=work / "replays"
    )

    assert len(unknown.gets) == gets  # the tool did run, live
    assert verdict.counterfactual_outcome is not None
    assert verdict.counterfactual_outcome["exit_code"] == 0, verdict.reason
    assert verdict.verdict is Verdict.INCONCLUSIVE, verdict.reason
    assert word in verdict.reason
    (replay_dir,) = list((work / "replays").iterdir())
    doc = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    assert doc["intervention"][flag] is True


@pytest.mark.parametrize(
    ("events", "connected", "unobserved", "observed"),
    [
        ([], False, False, True),
        ([{"event": "network_live", "host": "192.0.2.1", "port": 443, "pid": 1}],
         True, False, True),
        ([{"event": "child_process", "argv0": "sh", "pid": 1}], False, True, True),
        (None, False, False, False),  # the network observer never installed
    ],
    ids=["quiet", "connection", "child", "no-network-observer"],
)
def test_the_intervention_records_what_its_re_run_reached(
    events: list[dict[str, Any]] | None, connected: bool, unobserved: bool, observed: bool
) -> None:
    from novafabric.replay._engine import _account_live_calls

    started = [{"event": "observer_started", "role": "root", "pid": 1},
               {"event": "installed", "pid": 1},
               {"event": "process_observer_installed", "pid": 1}]
    if events is not None:
        started.append({"event": "network_observer_installed", "pid": 1})
    meta: dict[str, Any] = {}

    assert _account_live_calls(meta, started + (events or [])) is None
    assert meta["network_connection_observed"] is connected
    assert meta["child_process_unobserved"] is unobserved
    assert meta["replay_observed"] is observed


# ── the path rule ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("url", "path"),
    [
        ("https://h/v1/chat/completions?api-version=1", "/chat/completions"),
        ("https://h/openai/deployments/d/completions", "/completions"),
        ("https://h/v1/responses/", "/responses"),
        ("https://h/api/embeddings", "/embeddings"),
        ("https://h/v1/Messages", "/messages"),
        ("https://h/v1beta/models/g:generateContent?key=k", ":generateContent"),
        ("https://h/v1beta/models/g:streamGenerateContent", ":streamGenerateContent"),
        ("http://h/v1/chat%2Fcompletions", "/chat/completions"),
        ("http://[bad/v1/messages?x=1", "/messages"),  # unparseable is not a way round
        ("https://h/v1/messages/count_tokens", None),
        ("https://h/v1/mycompletions", None),
        ("https://h/v1/files", None),
        ("https://h/redirect?to=/v1/messages", None),
        ("", None),
        ("http://h:11434/api/chat", "/api/chat"),
        ("http://h/ollama/API/%67enerate/", "/api/generate"),
        ("http://h/api/x/..%2Fchat", "/api/chat"),
        ("https://api.cohere.com/v2/chat", "/v2/chat"),
        ("https://h/model/m/converse", "/model/{modelId}/converse"),
        ("https://h/model/m/converse-stream", "/model/{modelId}/converse-stream"),
        ("http://gateway/bedrock/model/m/invoke", "/model/{modelId}/invoke"),
        (  # an ARN model id, percent-encoded as botocore sends it
            "https://h/model/arn%3Aaws%3Abedrock%3Aus-east-1%3A1%3Ainference-profile"
            "%2Fus.anthropic.claude-v1%3A0/invoke-with-response-stream",
            "/model/{modelId}/invoke-with-response-stream",
        ),
        # an action name alone is not a model call
        ("https://h/invoke", None),
        ("https://h/api/v1/functions/f/invoke", None),
        ("https://h/converse", None),
        ("https://h/model/invoke", None),
        ("https://h/model/a/b/invoke", None),
        ("https://h/models/m/invoke", None),
        ("https://h/model/m/invoke/status", None),
        ("https://h/model/m/count-tokens", None),
        ("https://h/api/chats", None),
        ("https://h/api/chat.postMessage", None),
        ("https://h/v1/chat", None),
        ("https://h/generate", None),
    ],
)
def test_model_api_path(url: str, path: str | None) -> None:
    assert model_api_path(url) == path


@pytest.mark.parametrize("model_id", [
    "amazon.titan-text-express-v1",
    "anthropic.claude-3-haiku-20240307-v1:0",
    "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-v1:0",
])
def test_the_path_rule_knows_every_bedrock_operation_that_generates(model_id: str) -> None:
    """The paths are read from botocore's own service model, not written from memory."""
    session = pytest.importorskip("botocore.session")
    service = session.get_session().get_service_model("bedrock-runtime")
    names = [n for n in service.operation_names if n.startswith(("Converse", "InvokeModel"))]
    assert {"Converse", "ConverseStream", "InvokeModel",
            "InvokeModelWithResponseStream"} <= set(names)
    for name in names:
        uri = service.operation_model(name).http["requestUri"]
        url = "https://h" + uri.replace("{modelId}", quote(model_id, safe=""))
        assert model_api_path(url) == uri, name
