"""A model call the capture never recorded is never a faithful replay.

The workload makes every recorded call through the ``openai`` SDK (served from the
capsule at replay) and then one more ``POST`` to the same model host, below the SDK,
through the client's ``httpx.MockTransport``, and discards the answer. Nothing opens a
socket, so ``unserved_network`` cannot see it, and the outcome is exactly the recorded
one. Before this rule the replay read ``status: success``, ``model_calls_live: 0`` and
``fidelity.verdict: faithful``.

The oracle that the extra call ran is the workload's own log, written through libc so
the replay's file observer never sees it (it is the test's instrument, not an effect of
the workload). The served SDK calls never reach the transport, so the log holds one line
per request that did.

Unit tests at the end pin the rule's edges on ``MockModelDispatcher`` directly.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import yaml
from _mocked_replay_agent import openai_body
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("openai")
httpx = pytest.importorskip("httpx")

from novafabric.replay._client_transport import handled_upstream  # noqa: E402
from novafabric.replay._contract import ReplayEventLog, read_events, summarize  # noqa: E402
from novafabric.replay._dispatcher import MockModelDispatcher  # noqa: E402
from novafabric.replay._unrecorded_model_call import (  # noqa: E402
    UNRECORDED_MODEL_CALL,
    UNRECORDED_MODEL_SURFACE,
    model_host,
    recorded_model_hosts,
    unrecorded_model_call_divergence,
)

runner = CliRunner()

HOST = "http://model.invalid"

AGENT = r'''
import ctypes, json, os
import httpx, openai

PHASE = os.environ["XL_PHASE"]
CANNED = os.environ.get("XL_CANNED")
_LIBC = ctypes.CDLL(None, use_errno=True)
_LIBC.fopen.restype = ctypes.c_void_p
_LIBC.fopen.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
_LIBC.fputs.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
_LIBC.fclose.argtypes = [ctypes.c_void_p]


def hit(line):
    """The test's oracle: one line per request that reached the transport (libc, unobserved)."""
    fh = _LIBC.fopen(os.fsencode(os.environ["XL_HITS"]), b"a")
    _LIBC.fputs((line + "\n").encode(), fh)
    _LIBC.fclose(fh)


def handler(request):
    body = json.loads(request.content or b"{}")
    prompt = (body.get("messages") or [{}])[-1].get("content")
    hit(f"{PHASE} {request.method} {request.url.path} {prompt}")
    if CANNED:
        data = json.loads(CANNED)
        data["choices"][0]["message"]["content"] = f"capture-answer:{prompt}"
        return httpx.Response(200, json=data)
    return httpx.Response(200, json={"choices": [{"message": {"content": f"LIVE:{prompt}"}}]})


http_client = httpx.Client(transport=httpx.MockTransport(handler))
client = openai.OpenAI(api_key="sk-test-not-a-key", base_url="http://model.invalid/v1",
                       http_client=http_client)
answers = [
    client.chat.completions.create(
        model="gpt-x", messages=[{"role": "user", "content": p}]
    ).choices[0].message.content
    for p in ("q1", "q2")
]
extra = os.environ.get("XL_EXTRA", "")
if extra == "post":
    # One more model call below the SDK, to the recorded host; its answer is discarded.
    http_client.post("http://model.invalid/v1/chat/completions",
                     json={"model": "gpt-x", "messages": [{"role": "user", "content": "extra"}]})
print("answers:", answers)
'''


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT, encoding="utf-8")
    for var in ("FORCE_COLOR", "COLORTERM", "XL_CANNED", "XL_EXTRA", "XL_PHASE"):
        monkeypatch.delenv(var, raising=False)
    hits = tmp_path / "hits.log"
    monkeypatch.setenv("XL_HITS", str(hits))
    monkeypatch.chdir(tmp_path)
    return {"agent": agent, "hits": hits, "runs": tmp_path / "runs",
            "replays": tmp_path / "replays"}


def _hits(env: dict[str, Path]) -> list[str]:
    return env["hits"].read_text().splitlines() if env["hits"].exists() else []


def _capture(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XL_PHASE", "capture")
    monkeypatch.setenv("XL_CANNED", json.dumps(openai_body(content="x", rid="r1")))
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    monkeypatch.delenv("XL_CANNED")
    capsules = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    assert len(capsules) == 1, result.output
    assert _hits(env) == [
        "capture POST /v1/chat/completions q1",
        "capture POST /v1/chat/completions q2",
    ]
    env["hits"].unlink()
    records = [
        json.loads(line)
        for line in (capsules[0] / "model-calls.jsonl").read_text().splitlines()
        if line.strip()
    ]
    # The capsule names the host the recorded calls went to: the rule's only input.
    assert {model_host(r.get("endpoint")) for r in records} == {"model.invalid:80"}
    return capsules[0]


def _replay(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsule: Path, phase: str,
    *args: str,
) -> tuple[Any, dict[str, Any]]:
    monkeypatch.setenv("XL_PHASE", phase)
    before = set(env["replays"].iterdir()) if env["replays"].exists() else set()
    result = runner.invoke(app, ["replay", str(capsule), "-o", str(env["replays"]), *args])
    (replay_dir,) = set(env["replays"].iterdir()) - before
    return result, yaml.safe_load((replay_dir / "replay_result.yaml").read_text())


def _kinds(doc: dict[str, Any]) -> list[str]:
    return [d["kind"] for d in doc["replay_contract"]["divergences"]]


def test_the_same_capsule_without_the_extra_call_is_faithful(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The positive control: the runs below differ from this one by the extra call only."""
    capsule = _capture(env, monkeypatch)
    result, doc = _replay(env, monkeypatch, capsule, "replay", "--require-faithful")
    assert result.exit_code == 0, (result.output, doc)
    assert _hits(env) == []  # both recorded calls served, nothing reached the transport
    assert doc["status"] == "success"
    assert doc["fidelity"]["verdict"] == "faithful", doc["fidelity"]
    assert doc["replay_contract"]["model_calls_live"] == 0
    assert doc["model_calls_mocked"] == 2


def test_an_extra_live_call_after_every_recorded_call_is_served_is_not_faithful(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("XL_EXTRA", "post")
    result, doc = _replay(env, monkeypatch, capsule, "replay-extra")

    # the oracle: exactly one request went out, the extra one; the recorded calls were served
    assert _hits(env) == ["replay-extra POST /v1/chat/completions extra"]
    assert doc["model_calls_mocked"] == 2
    contract = doc["replay_contract"]
    assert contract["model_calls_unconsumed"] == 0
    # the engine now agrees with the oracle
    assert contract["model_calls_live"] == 1
    assert _kinds(doc) == [UNRECORDED_MODEL_CALL]
    assert "model.invalid:80" in contract["divergences"][0]["message"]
    assert doc["status"] == "failure"
    assert result.exit_code != 0, result.output
    fidelity = doc["fidelity"]
    assert fidelity["verdict"] != "faithful", fidelity
    live = [c for c in fidelity["checks"] if c["name"] == "live_calls"]
    assert live and live[0]["equal"] is False, fidelity["checks"]


def test_require_faithful_exits_4_on_an_extra_live_call(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("XL_EXTRA", "post")
    result, doc = _replay(env, monkeypatch, capsule, "replay-gate", "--require-faithful")
    assert _hits(env) == ["replay-gate POST /v1/chat/completions extra"]
    assert doc["fidelity"]["verdict"] != "faithful"
    assert result.exit_code == 4, result.output
    assert "--require-faithful" in result.output


def test_permissive_counts_the_extra_call_without_a_divergence_and_is_not_faithful(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("XL_EXTRA", "post")
    result, doc = _replay(
        env, monkeypatch, capsule, "replay-permissive", "--permissive", "--require-faithful"
    )
    assert _hits(env) == ["replay-permissive POST /v1/chat/completions extra"]
    assert doc["replay_contract"]["model_calls_live"] == 1
    assert UNRECORDED_MODEL_CALL not in _kinds(doc)
    assert doc["fidelity"]["verdict"] != "faithful"
    assert result.exit_code == 4, result.output


# ── unit: the rule's edges on the dispatcher ─────────────────────────────────

ENDPOINT = f"{HOST}/v1/"
OLLAMA = "http://127.0.0.1:11434"


def _openai_record(endpoint: str = ENDPOINT, system: str = "openai") -> dict[str, Any]:
    return {
        "model_call_id": "m1",
        "gen_ai.system": system,
        "status": "success",
        "endpoint": endpoint,
        "gen_ai.response.choices": [{"index": 0, "finish_reason": "stop",
                                     "message": {"role": "assistant", "content": "a"}}],
        "extensions": {"io.novafabric.record_role": "logical"},
    }


class _Seen:
    def __init__(self) -> None:
        self.requests: list[str] = []

    def __call__(self, request: Any) -> Any:
        self.requests.append(f"{request.method} {request.url}")
        return httpx.Response(200, json={"ok": True})


@contextmanager
def _installed(
    records: list[dict[str, Any]], log: Path, policy: str = "fail"
) -> Iterator[MockModelDispatcher]:
    dispatcher = MockModelDispatcher(records, divergence_policy=policy,
                                     events=ReplayEventLog(log))
    dispatcher.install()
    try:
        yield dispatcher
    finally:
        dispatcher.uninstall()


def _events(log: Path, kind: str) -> list[dict[str, Any]]:
    return [e for e in read_events(log) if e.get("event") == kind]


def test_strict_counts_and_diverges_but_never_refuses_the_request(tmp_path: Path) -> None:
    log, seen = tmp_path / "events.jsonl", _Seen()
    records = [_openai_record()]
    with _installed(records, log), httpx.Client(transport=httpx.MockTransport(seen)) as c:
        response = c.post(f"{HOST}/v1/chat/completions", json={"messages": []})
    assert response.status_code == 200  # the workload is not changed by the check
    assert seen.requests == [f"POST {HOST}/v1/chat/completions"]
    (live,) = _events(log, "model_live")
    assert live["unrecorded"] is True and live["surface"] == UNRECORDED_MODEL_SURFACE
    assert live["host"] == "model.invalid:80" and live["system"] == "openai"
    (divergence,) = _events(log, "divergence")
    assert divergence["kind"] == UNRECORDED_MODEL_CALL
    report = summarize(records, [], read_events(log), divergence_policy="fail",
                       substitute_tools=True)
    assert report.model_calls_live == 1
    assert report.model_calls_unmatched == 0  # it is not a recorded call gone wrong
    assert UNRECORDED_MODEL_CALL in [d["kind"] for d in report.divergences]


def test_an_async_extra_call_is_counted_the_same_way(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"

    async def handler(request: Any) -> Any:
        return httpx.Response(200, json={"ok": True})

    async def send() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await client.post(f"{HOST}/v1/responses", json={"input": "x"})

    with _installed([_openai_record()], log):
        asyncio.run(send())
    assert len(_events(log, "model_live")) == 1
    assert len(_events(log, "divergence")) == 1


def test_permissive_counts_it_and_adds_no_divergence(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    with _installed([_openai_record()], log, policy="warn"), httpx.Client(
        transport=httpx.MockTransport(_Seen())
    ) as client:
        client.post(f"{HOST}/v1/chat/completions", json={})
    assert len(_events(log, "model_live")) == 1
    assert _events(log, "divergence") == []


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("GET", f"{HOST}/v1/models"),  # runs no model
        ("POST", "http://other.invalid/v1/chat/completions"),  # a host the capsule never named
        ("POST", "http://model.invalid:8080/v1/chat/completions"),  # another port
    ],
)
def test_a_request_that_is_not_a_model_call_to_a_recorded_host_is_not_counted(
    tmp_path: Path, method: str, url: str
) -> None:
    log, seen = tmp_path / "events.jsonl", _Seen()
    with _installed([_openai_record()], log), httpx.Client(
        transport=httpx.MockTransport(seen)
    ) as client:
        client.request(method, url, json={})
    assert len(seen.requests) == 1
    assert _events(log, "model_live") == [] and _events(log, "divergence") == []


def test_a_metadata_request_to_a_recorded_ollama_host_is_not_counted(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    records = [_openai_record(f"{OLLAMA}/api/chat", system="ollama")]
    with _installed(records, log), httpx.Client(transport=httpx.MockTransport(_Seen())) as c:
        c.post(f"{OLLAMA}/api/show", json={"model": "m"})
        assert _events(log, "model_live") == []
        c.post(f"{OLLAMA}/api/embed", json={"model": "m", "input": "x"})  # runs a model
    assert len(_events(log, "model_live")) == 1


def test_a_request_already_handled_upstream_is_not_counted_again(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    with _installed([_openai_record()], log), handled_upstream(), httpx.Client(
        transport=httpx.MockTransport(_Seen())
    ) as client:
        client.post(f"{HOST}/v1/chat/completions", json={})
    assert _events(log, "model_live") == []


def test_a_capsule_whose_records_name_no_endpoint_counts_nothing(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    with _installed([_openai_record(endpoint="")], log), httpx.Client(
        transport=httpx.MockTransport(_Seen())
    ) as client:
        client.post(f"{HOST}/v1/chat/completions", json={})
    assert _events(log, "model_live") == []


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("http://model.invalid/v1/", "model.invalid:80"),
        ("https://API.example.com/v1/chat?key=secret", "api.example.com:443"),
        ("https://user:pw@api.example.com:8443/v1", "api.example.com:8443"),
        ("http://[::1]:11434/api/chat", "[::1]:11434"),
        ("", None),
        ("not a url", None),
        ("http://[bad", None),
        (None, None),
    ],
)
def test_model_host_keeps_host_and_port_only(url: Any, host: str | None) -> None:
    assert model_host(url) == host


def test_recorded_model_hosts_keeps_the_first_system_per_host() -> None:
    records = [
        _openai_record(),
        _openai_record(system="other"),
        _openai_record(endpoint=""),
        {"endpoint": f"{OLLAMA}/api/chat"},
        "not a record",
    ]
    assert recorded_model_hosts(records) == {
        "model.invalid:80": "openai",
        "127.0.0.1:11434": "unknown",
    }


def test_the_divergence_exists_only_under_the_strict_policy() -> None:
    assert unrecorded_model_call_divergence(
        divergence_policy="warn", host="h:1", method="post"
    ) is None
    divergence = unrecorded_model_call_divergence(
        divergence_policy="fail", host="h:1", method="post"
    )
    assert divergence is not None
    assert divergence["kind"] == UNRECORDED_MODEL_CALL and divergence["host"] == "h:1"
    assert divergence["message"].startswith("a POST request to h:1")
