"""Replaying a call that was retried or redirected while it was captured.

``requests`` and ``urllib3`` capture write one record for the call the program made,
with the URL it asked for and the final response. Each test captures a real program
that hits a redirect or a retried 503 on a local server, then replays the capsule
while the server is still up: a served replay must hand back the recorded response
and send nothing.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

AGENT_SOURCE = r'''
import json, os
import requests, urllib3
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

A = os.environ["SRV_A"]
KIND, PATH = os.environ["STEP"].split(":", 1)
BODY = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
RETRY = Retry(total=2, redirect=3, status_forcelist=[503], allowed_methods=None,
              raise_on_status=False)

if KIND == "requests":
    session = requests.Session()
    session.mount("http://", HTTPAdapter(max_retries=RETRY))
    r = session.post(A + PATH, json=BODY)
    seen = {"status": r.status_code, "body": r.json(), "url": r.url, "history": len(r.history)}
elif KIND.startswith("upload"):  # a redirect to B, then a POST of its own to B
    AWAY = A + "/v1/away"
    if KIND == "upload-httpx":
        import httpx
        httpx.post(AWAY, json=BODY, follow_redirects=True)
    elif KIND == "upload-httpx-async":
        import asyncio, httpx

        async def post():
            async with httpx.AsyncClient(follow_redirects=True) as client:
                await client.post(AWAY, json=BODY)

        asyncio.run(post())
    elif KIND == "upload-aiohttp":
        import aiohttp, asyncio

        async def post():
            async with aiohttp.ClientSession() as session:
                async with session.post(AWAY, json=BODY) as response:
                    await response.read()

        asyncio.run(post())
    else:
        requests.post(AWAY, json=BODY)
    r = requests.post(os.environ["SRV_B"] + PATH, data=b"x")
    seen = {"status": r.status_code}
else:
    if KIND == "bedrock":
        BODY = {"messages": [{"role": "user", "content": [{"text": "hi"}]}]}
    raw = json.dumps(BODY).encode()
    if KIND == "manager":
        r = urllib3.PoolManager().request("POST", A + PATH, body=raw, retries=RETRY)
    else:
        pool = urllib3.connectionpool.connection_from_url(A)
        r = pool.urlopen("POST", PATH, body=raw, retries=RETRY)
    seen = {"status": r.status, "body": json.loads(r.data)}
with open(os.environ["OUT"], "w") as fh:
    json.dump(seen, fh)
'''


@dataclass
class _Server:
    """``/v1/flaky`` 503 then 200, ``/v1/down`` always 503, ``/v1/moved`` 307 to
    ``/v1/ok``, ``/v1/away`` 307 to ``/v1/ok`` on the other server; the ``/model/``
    routes are the same for a Bedrock ``converse`` call."""

    hits: list[str] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    tag: str = "captured"
    url: str = ""
    other: str = ""


def _handler(state: _Server) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _serve(self) -> None:
            self.rfile.read(int(self.headers.get("content-length") or 0))
            state.hits.append(self.path)
            first = self.path not in state.seen
            state.seen.add(self.path)
            status, location = 200, None
            if self.path == "/v1/down" or ("flaky" in self.path and first):
                status = 503
            elif self.path == "/v1/moved":
                status, location = 307, "/v1/ok"
            elif self.path == "/v1/away":
                status, location = 307, state.other + "/v1/ok"
            elif self.path == "/model/moved/converse":
                status, location = 307, "/model/ok/converse"
            body: dict[str, Any] = {"tag": state.tag, "path": self.path}
            if self.path.startswith("/model/"):
                body = {
                    "output": {"message": {"role": "assistant",
                                           "content": [{"text": state.tag}]}},
                    "stopReason": "end_turn",
                    "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                }
            data = json.dumps(body).encode()
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _serve  # noqa: N815 -- http.server's names

        def log_message(self, *_args: Any) -> None:
            pass

    return Handler


@pytest.fixture
def servers() -> Iterator[tuple[_Server, _Server]]:
    states = (_Server(), _Server())
    running = [ThreadingHTTPServer(("127.0.0.1", 0), _handler(s)) for s in states]
    for state, server in zip(states, running):
        state.url = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
    states[0].other, states[1].other = states[1].url, states[0].url
    yield states
    for server in running:
        server.shutdown()
        server.server_close()


@dataclass
class _Run:
    tmp: Path
    servers: tuple[_Server, _Server]
    monkeypatch: pytest.MonkeyPatch
    sent_at_capture: int = 0

    @property
    def hits(self) -> list[str]:
        return self.servers[0].hits + self.servers[1].hits

    def _program_output(self) -> Any:
        out = self.tmp / "out.json"
        if not out.exists():
            return None
        seen = json.loads(out.read_text())
        out.unlink()
        return seen

    def capture(self, step: str) -> tuple[Path, Any, list[dict[str, Any]]]:
        self.monkeypatch.setenv("STEP", step)
        runs = self.tmp / "runs"
        result = runner.invoke(
            app,
            ["capture", "--output-dir", str(runs), sys.executable, str(self.tmp / "agent.py")],
        )
        assert result.exit_code == 0, result.output
        self.sent_at_capture = len(self.hits)
        (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
        text = (capsule / "model-calls.jsonl").read_text()
        records = [json.loads(line) for line in text.splitlines() if line.strip()]
        for server in self.servers:
            server.hits.clear()
            server.seen.clear()
            server.tag = "live-at-replay"
        return capsule, self._program_output(), records

    def replay(self, capsule: Path, mode: str) -> tuple[dict[str, Any], Any]:
        args: list[str] = []
        if mode == "permissive":
            args = ["--permissive"]
        elif mode == "intervention":
            spec = self.tmp / "spec.yaml"
            spec.write_text(yaml.safe_dump({
                "target": {"stream": "model-calls", "event_index": 0},
                "mutate_payload": {"gen_ai.response.finish_reasons": ["length"]},
            }))
            args = ["--mode", "intervention", "--intervention-file", str(spec)]
        replays = self.tmp / f"replays-{mode}"
        result = runner.invoke(app, ["replay", str(capsule), "-o", str(replays), *args])
        (replay_dir,) = list(replays.iterdir())
        summary = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
        assert result.exit_code == (0 if summary["status"] == "success" else 1), result.output
        return summary, self._program_output()


@pytest.fixture
def run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, servers: tuple[_Server, _Server],
) -> _Run:
    a, b = servers
    (tmp_path / "agent.py").write_text(AGENT_SOURCE)
    registry = tmp_path / "registry.yaml"
    registry.write_text(yaml.safe_dump({"schema_version": "0.1.0", "patterns": [
        {"match": f"{s.url}/v1/", "gen_ai_system": "local.openai-compatible"} for s in servers
    ]}))
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))
    monkeypatch.setenv("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", a.url)
    monkeypatch.setenv("SRV_A", a.url)
    monkeypatch.setenv("SRV_B", b.url)
    monkeypatch.setenv("OUT", str(tmp_path / "out.json"))
    for var in ("FORCE_COLOR", "COLORTERM", "OLLAMA_BASE_URL", "OLLAMA_HOST",
                "NOVAFABRIC_CAPTURE_WIRE_RESPONSES", "HTTP_PROXY", "HTTPS_PROXY",
                "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    return _Run(tmp_path, servers, monkeypatch)


@pytest.mark.parametrize(("step", "asked", "sent", "status"), [
    ("requests:/v1/moved", "/v1/moved", 2, 200),
    ("requests:/v1/away", "/v1/away", 2, 200),
    ("requests:/v1/flaky", "/v1/flaky", 2, 200),
    ("requests:/v1/down", "/v1/down", 3, 503),
    ("bedrock:/model/flaky/converse", "/model/flaky/converse", 2, 200),
    ("bedrock:/model/moved/converse", "/model/moved/converse", 2, 200),
])
def test_one_record_replays_the_final_response_and_sends_nothing(
    run: _Run, step: str, asked: str, sent: int, status: int,
) -> None:
    a = run.servers[0]
    capsule, captured, records = run.capture(step)
    assert len(records) == 1
    assert (run.sent_at_capture, captured["status"]) == (sent, status)
    assert [r["endpoint"] for r in records] == [a.url + asked]

    for mode in ("strict", "intervention"):
        summary, replayed = run.replay(capsule, mode)
        assert run.hits == [], (mode, "the replay sent a request")
        assert summary["status"] == "success", (mode, summary)
        assert (replayed["status"], replayed["body"]) == (status, captured["body"]), mode
        if "url" in replayed:
            # The redirect is not re-enacted: the response is served at the URL asked for.
            assert (replayed["url"], replayed["history"]) == (a.url + asked, 0), mode
        if mode == "intervention":
            meta = summary["intervention"]
            assert (meta["model_calls_live"], meta["model_calls_refused"]) == (0, 0)
        else:
            assert summary["replay_contract"]["model_calls_live"] == 0, mode
            assert summary["queues_fully_consumed"] is True, mode


@pytest.mark.parametrize(("step", "records_written"), [
    ("urllib3:/v1/flaky", 1),
    ("urllib3:/v1/moved", 1),
    ("manager:/v1/moved", 2),  # PoolManager follows above urlopen: a call per hop
])
def test_urllib3_without_a_recorded_response_sends_nothing_unless_permissive(
    run: _Run, step: str, records_written: int,
) -> None:
    capsule, _, records = run.capture(step)
    assert len(records) == records_written

    summary, replayed = run.replay(capsule, "strict")
    assert run.hits == [] and replayed is None
    assert (summary["status"], summary["error"]["type"]) == (
        "aborted", "ModelSurfaceNotServable"
    )

    # Intervention runs the program and refuses the call where it is made.
    summary, replayed = run.replay(capsule, "intervention")
    assert run.hits == [] and replayed is None
    assert summary["status"] == "failure", summary
    assert summary["intervention"]["model_calls_refused"] == 1

    summary, replayed = run.replay(capsule, "permissive")
    assert replayed["body"]["tag"] == "live-at-replay"
    assert summary["replay_contract"]["model_calls_live"] == len(run.hits) == 2


@pytest.mark.parametrize(
    "kind", ["upload", "upload-httpx", "upload-httpx-async"],
)
def test_a_redirect_target_is_still_a_recorded_host_and_adds_no_request(
    run: _Run, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    """B has a network event and no model-call record: replay serves the one call,
    and still refuses a POST to B that no record answers."""
    b = run.servers[1]
    if kind != "upload":  # these clients' responses are recorded only with the opt-in
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    capsule, _, records = run.capture(kind + ":/upload")
    assert len(records) == 1
    events = (capsule / "network_events.jsonl").read_text().splitlines()
    assert [json.loads(line)["url"] for line in events] == [
        run.servers[0].url + "/v1/away", b.url + "/v1/ok",
    ]

    summary, replayed = run.replay(capsule, "strict")
    assert run.hits == [] and replayed is None
    assert summary["status"] == "failure", summary

    summary, replayed = run.replay(capsule, "permissive")
    assert run.hits == ["/upload"] and replayed == {"status": 200}
    assert summary["replay_contract"]["model_calls_live"] == 1


def test_an_aiohttp_redirect_target_is_a_recorded_host(run: _Run) -> None:
    """aiohttp keeps no redirected response, so strict replay refuses to start; a
    permissive one counts the POST to B as live beside the recorded call."""
    capsule, _, records = run.capture("upload-aiohttp:/upload")
    assert len(records) == 1

    summary, _ = run.replay(capsule, "strict")
    assert run.hits == [] and summary["status"] == "aborted", summary

    summary, replayed = run.replay(capsule, "permissive")
    assert replayed == {"status": 200}
    assert summary["replay_contract"]["model_calls_live"] == 2
