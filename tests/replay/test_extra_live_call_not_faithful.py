"""A model call the capture never recorded is never a faithful replay.

The workload makes every recorded call through the ``openai`` SDK (served from the
capsule at replay) and then one more ``POST`` to the same model host, below the SDK,
through the client's ``httpx.MockTransport``, and discards the answer. Nothing opens a
socket, so ``unserved_network`` cannot see it, and the outcome is exactly the recorded
one. Before this rule the replay read ``status: success``, ``model_calls_live: 0`` and
``fidelity.verdict: faithful``. A strict replay now refuses that call before it is sent;
``--permissive`` sends it and reports it.

The oracle that the extra call ran is the workload's own log, written through libc so
the replay's file observer never sees it (it is the test's instrument, not an effect of
the workload). The served SDK calls never reach the transport, so the log holds one line
per request that did.

The Anthropic section repeats the extra request for Messages served through the stand-in
``anthropic`` package (so the transport is under the test's control): once through an ``httpx``
client to the provider's host, and once straight into the stand-in below the replaced
``Messages.create``, where no transport exists for replay to observe.

Unit tests at the end pin the rule's edges on ``MockModelDispatcher`` directly.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import yaml
from _mocked_replay_agent import openai_body, write_fake_anthropic
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("openai")
httpx = pytest.importorskip("httpx")

from novafabric.replay._client_transport import handled_upstream  # noqa: E402
from novafabric.replay._contract import ReplayEventLog, read_events, summarize  # noqa: E402
from novafabric.replay._dispatcher import MockModelDispatcher  # noqa: E402
from novafabric.replay._errors import ReplayDivergenceError  # noqa: E402
from novafabric.replay._unrecorded_model_call import (  # noqa: E402
    UNRECORDED_MODEL_CALL,
    UNRECORDED_MODEL_SURFACE,
    model_host,
    recorded_model_hosts,
    recorded_model_systems,
    registry_model_system,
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
if os.environ.get("XL_FULL_LOG"):
    # From here on the replay event log cannot be written (a full disk, say).
    import novafabric.replay._child_observer as _writer
    def _full(*args, **kwargs):
        raise OSError(28, "No space left on device")
    _writer.open = _full
if extra == "post":
    # One more model call below the SDK, to the recorded host; its answer is discarded.
    http_client.post("http://model.invalid/v1/chat/completions",
                     json={"model": "gpt-x", "messages": [{"role": "user", "content": "extra"}]})
elif extra == "stream":
    # The same, streamed: the body is read chunk by chunk and dropped.
    with http_client.stream(
        "POST", "http://model.invalid/v1/chat/completions",
        json={"model": "gpt-x", "stream": True,
              "messages": [{"role": "user", "content": "extra"}]},
    ) as response:
        for _ in response.iter_bytes():
            pass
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


def test_an_extra_call_after_every_recorded_call_is_served_is_refused(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("XL_EXTRA", "post")
    result, doc = _replay(env, monkeypatch, capsule, "replay-extra")

    # the oracle: the recorded calls were served and the extra one was not sent
    assert _hits(env) == []
    assert doc["model_calls_mocked"] == 2
    contract = doc["replay_contract"]
    assert contract["model_calls_unconsumed"] == 0
    assert contract["model_calls_live"] == 0
    assert _kinds(doc) == [UNRECORDED_MODEL_CALL]
    assert "model.invalid:80" in contract["divergences"][0]["message"]
    assert doc["status"] == "failure"
    assert result.exit_code == 1, result.output
    fidelity = doc["fidelity"]
    assert fidelity["verdict"] != "faithful", fidelity


def test_require_faithful_exits_4_on_a_refused_extra_call(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("XL_EXTRA", "post")
    result, doc = _replay(env, monkeypatch, capsule, "replay-gate", "--require-faithful")
    assert _hits(env) == []
    assert doc["fidelity"]["verdict"] != "faithful"
    assert result.exit_code == 4, result.output
    assert "--require-faithful" in result.output


def test_an_extra_streamed_call_is_refused_the_same_way(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("XL_EXTRA", "stream")
    result, doc = _replay(env, monkeypatch, capsule, "replay-stream")
    assert _hits(env) == []
    assert doc["model_calls_mocked"] == 2
    assert doc["replay_contract"]["model_calls_live"] == 0
    assert _kinds(doc) == [UNRECORDED_MODEL_CALL]
    assert doc["fidelity"]["verdict"] != "faithful"
    assert result.exit_code == 1, result.output


def test_an_extra_call_whose_log_line_was_lost_is_not_faithful(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The event log stops taking lines before the extra call, and never recovers."""
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("XL_EXTRA", "post")
    monkeypatch.setenv("XL_FULL_LOG", "1")
    result, doc = _replay(env, monkeypatch, capsule, "replay-full-log")
    assert _hits(env) == []  # refused whether or not the log takes the line
    assert "event_log_incomplete" in _kinds(doc)
    assert doc["fidelity"]["verdict"] != "faithful"
    assert result.exit_code == 1, result.output


def test_a_run_whose_last_log_lines_were_lost_is_not_faithful(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No extra call: the same faithful run, but the event log stops taking lines after
    the recorded calls. Only the writers' ledgers show the loss."""
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("XL_FULL_LOG", "1")
    result, doc = _replay(env, monkeypatch, capsule, "replay-lost-tail")
    assert doc["replay_contract"]["model_calls_live"] == 0
    assert _kinds(doc) == ["event_log_incomplete"]
    assert doc["fidelity"]["verdict"] != "faithful"
    assert result.exit_code == 1, result.output


def test_permissive_sends_the_extra_call_and_reports_it(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("XL_EXTRA", "post")
    result, doc = _replay(
        env, monkeypatch, capsule, "replay-permissive", "--permissive", "--require-faithful"
    )
    assert _hits(env) == ["replay-permissive POST /v1/chat/completions extra"]
    assert doc["replay_contract"]["model_calls_live"] == 1
    assert _kinds(doc) == [UNRECORDED_MODEL_CALL]  # reported, never a failure
    assert doc["status"] == "success"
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


def test_strict_refuses_the_request_and_diverges(tmp_path: Path) -> None:
    log, seen = tmp_path / "events.jsonl", _Seen()
    records = [_openai_record()]
    with _installed(records, log), httpx.Client(transport=httpx.MockTransport(seen)) as c:
        with pytest.raises(ReplayDivergenceError, match="refused"):
            c.post(f"{HOST}/v1/chat/completions", json={"messages": []})
    assert seen.requests == []  # nothing was sent
    assert _events(log, "model_live") == []
    (divergence,) = _events(log, "divergence")
    assert divergence["kind"] == UNRECORDED_MODEL_CALL
    report = summarize(records, [], read_events(log), divergence_policy="fail",
                       substitute_tools=True)
    assert report.model_calls_live == 0
    assert report.model_calls_unmatched == 0  # it is not a recorded call gone wrong
    assert UNRECORDED_MODEL_CALL in [d["kind"] for d in report.divergences]


def test_an_async_extra_call_is_refused_the_same_way(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"

    async def handler(request: Any) -> Any:
        return httpx.Response(200, json={"ok": True})

    async def send() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await client.post(f"{HOST}/v1/responses", json={"input": "x"})

    with _installed([_openai_record()], log):
        with pytest.raises(ReplayDivergenceError, match="refused"):
            asyncio.run(send())
    assert _events(log, "model_live") == []
    assert len(_events(log, "divergence")) == 1


def test_permissive_sends_it_counts_it_and_reports_it(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    with _installed([_openai_record()], log, policy="warn"), httpx.Client(
        transport=httpx.MockTransport(_Seen())
    ) as client:
        client.post(f"{HOST}/v1/chat/completions", json={})
    (live,) = _events(log, "model_live")
    assert live["unrecorded"] is True and live["surface"] == UNRECORDED_MODEL_SURFACE
    assert live["host"] == "model.invalid:80" and live["system"] == "openai"
    (divergence,) = _events(log, "divergence")
    assert divergence["policy"] == "warn"


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("GET", f"{HOST}/v1/models"),  # runs no model
        ("POST", "http://other.invalid/v1/files"),  # a host the capsule never named
        ("POST", "http://model.invalid:8080/v1/files"),  # another port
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
    with _installed(records, log, policy="warn"), httpx.Client(transport=httpx.MockTransport(_Seen())) as c:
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
        client.post(f"{HOST}/v1/files", json={})
    assert _events(log, "model_live") == []


def test_a_registry_host_of_a_recorded_provider_is_counted_without_an_endpoint(
    tmp_path: Path,
) -> None:
    """The Anthropic hook records no endpoint; the URL registry names the provider's host."""
    log = tmp_path / "events.jsonl"
    records = [_openai_record(endpoint="", system="anthropic")]
    with _installed(records, log, policy="warn"), httpx.Client(
        transport=httpx.MockTransport(_Seen())
    ) as client:
        client.post("https://api.anthropic.com/v1/messages", json={})
        # a registry host of a provider the capsule recorded no call for: not this rule's
        client.post("https://api.openai.com/v1/files", json={})
    (live,) = _events(log, "model_live")
    assert live["system"] == "anthropic" and live["host"] == "api.anthropic.com:443"
    assert len(_events(log, "divergence")) == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://model.invalid./v1/chat/completions",  # the recorded host, fully qualified
        "http://MODEL.INVALID/v1/chat/completions",
    ],
)
def test_the_recorded_host_in_another_spelling_is_still_counted(tmp_path: Path, url: str) -> None:
    log = tmp_path / "events.jsonl"
    with _installed([_openai_record()], log, policy="warn"), httpx.Client(
        transport=httpx.MockTransport(_Seen())
    ) as client:
        client.post(url, json={})
    assert len(_events(log, "model_live")) == 1


@pytest.mark.parametrize(
    ("recorded", "requested"),
    [
        ("http://bücher.example/v1/", "http://xn--bcher-kva.example/v1/chat/completions"),
        ("http://xn--bcher-kva.example/v1/", "http://bücher.example/v1/chat/completions"),
    ],
)
def test_an_idn_host_is_compared_in_punycode_on_both_sides(
    tmp_path: Path, recorded: str, requested: str
) -> None:
    log = tmp_path / "events.jsonl"
    with _installed([_openai_record(endpoint=recorded)], log, policy="warn"), httpx.Client(
        transport=httpx.MockTransport(_Seen())
    ) as client:
        client.post(requested, json={})
    (live,) = _events(log, "model_live")
    assert live["host"] == "xn--bcher-kva.example:80"


@pytest.mark.parametrize(
    "url",
    [
        "https://api.anthropic.com.proxy.example/v1/files",  # look-alike host
        "https://hooks.example/relay?u=api.anthropic.com",  # the host only in the query
        "https://hooks.example/api.anthropic.com/v1/files",  # the host only in the path
        "https://user@hooks.example/v1/files#api.anthropic.com",
        "https://api.anthropic.com:8443/v1/files",  # another port
    ],
)
def test_a_registry_host_must_be_the_request_host_not_a_substring(
    tmp_path: Path, url: str
) -> None:
    log, seen = tmp_path / "events.jsonl", _Seen()
    records = [_openai_record(endpoint="", system="anthropic")]
    with _installed(records, log), httpx.Client(transport=httpx.MockTransport(seen)) as c:
        c.post(url, json={})
    assert len(seen.requests) == 1
    assert _events(log, "model_live") == [] and _events(log, "divergence") == []


@pytest.mark.parametrize(
    "url",
    [
        "https://API.Anthropic.COM/v1/messages",
        "https://api.anthropic.com./v1/messages",
        "https://api.anthropic.com:443/v1/messages",
    ],
)
def test_a_registry_host_in_another_spelling_is_counted(tmp_path: Path, url: str) -> None:
    log = tmp_path / "events.jsonl"
    records = [_openai_record(endpoint="", system="anthropic")]
    with _installed(records, log, policy="warn"), httpx.Client(transport=httpx.MockTransport(_Seen())) as c:
        c.post(url, json={})
    assert len(_events(log, "model_live")) == 1


def test_registry_model_system_matches_hosts_exactly() -> None:
    from novafabric.capture.hooks import _url_registry

    # The vendored registry, whatever override the environment names.
    registry = _url_registry.load_url_registry(
        _override_path=_url_registry._VENDORED_DEFAULT_PATH
    )
    assert registry_model_system(registry, "https://api.anthropic.com/v1/messages") == "anthropic"
    assert registry_model_system(registry, "https://router.huggingface.co/x") is not None
    bedrock = "https://bedrock-runtime.eu-west-1.amazonaws.com/model/m/invoke"
    assert registry_model_system(registry, bedrock) == "aws.bedrock"
    for url in (
        "https://xbedrock-runtime.eu-west-1.amazonaws.com/",  # the prefix must begin the host
        "https://evil.example/bedrock-runtime.eu-west-1/invoke",
        "https://router.huggingface.co.evil.example/x",  # a regex entry, look-alike host
        "https://evil.example/?h=router.huggingface.co",
        "https://api.anthropic.com.evil.example/",
        "not a url",
        "",
    ):
        assert registry_model_system(registry, url) is None, url
    assert registry_model_system(object(), "https://api.anthropic.com/") is None


@pytest.mark.parametrize(
    ("match", "url", "system"),
    [
        # Both match the URL as substrings, as the registry's own lookup would, but
        # name no host: a path, a leading dot.
        ("proxy.example/openai", "https://proxy.example/openai/v1/chat", None),
        (".example.com", "https://api.example.com/v1/chat", None),
        ("proxy.example", "https://proxy.example/openai/v1/chat", "openai"),
        ("proxy.example:443", "https://proxy.example:443/v1/chat", "openai"),
        ("proxy.", "https://proxy.eu.example/v1/chat", "openai"),  # leading labels
    ],
)
def test_a_user_registry_entry_counts_only_as_a_host(
    match: str, url: str, system: str | None
) -> None:
    from types import SimpleNamespace

    from novafabric.capture.hooks._url_registry import UrlRegistry, UrlRegistryEntry

    registry = UrlRegistry(patterns=[UrlRegistryEntry(match=match, gen_ai_system="openai")])
    assert registry.gen_ai_system(url) == "openai"  # the registry's lookup is unchanged
    fake = SimpleNamespace(patterns=registry.patterns)
    assert registry_model_system(fake, url) == system
    assert registry_model_system(registry, url) == system


def test_redirects_are_judged_hop_by_hop(tmp_path: Path) -> None:
    """An unrecorded first hop is not counted; the hop a redirect sends to a counted host is,
    and so is a counted first hop whatever it redirects to."""
    log = tmp_path / "events.jsonl"
    hops: list[str] = []

    def handler(request: Any) -> Any:
        hops.append(f"{request.url.host}{request.url.path}")
        if request.url.path == "/start":
            return httpx.Response(307, headers={"location": f"{HOST}/v1/chat/completions"})
        if request.url.path == "/v1/away":
            return httpx.Response(307, headers={"location": "http://relay.example/done"})
        return httpx.Response(200, json={"ok": True})

    with _installed([_openai_record()], log, policy="warn"), httpx.Client(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as client:
        client.post("http://relay.example/start", json={})
        assert len(_events(log, "model_live")) == 1  # the second hop only
        client.post(f"{HOST}/v1/away", json={})
    assert hops == [
        "relay.example/start", "model.invalid/v1/chat/completions",
        "model.invalid/v1/away", "relay.example/done",
    ]
    assert len(_events(log, "model_live")) == 2  # plus the counted first hop of the second


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("http://model.invalid/v1/", "model.invalid:80"),
        ("https://API.example.com/v1/chat?key=secret", "api.example.com:443"),
        ("https://user:pw@api.example.com:8443/v1", "api.example.com:8443"),
        ("http://[::1]:11434/api/chat", "[::1]:11434"),
        ("http://model.invalid./v1/", "model.invalid:80"),  # fully qualified, trailing dot
        ("http://MODEL.Invalid../v1/", "model.invalid:80"),
        ("http://bücher.example/v1/", "xn--bcher-kva.example:80"),  # IDN -> punycode
        ("http://XN--BCHER-KVA.example/v1/", "xn--bcher-kva.example:80"),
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


def test_recorded_model_systems_leaves_out_unknown_and_non_records() -> None:
    records = [
        _openai_record(system="anthropic"),
        _openai_record(system="unknown"),
        {"gen_ai.system": ""},
        {"endpoint": ENDPOINT},
        "not a record",
    ]
    assert recorded_model_systems(records) == frozenset({"anthropic"})


def test_the_divergence_says_whether_the_request_was_sent() -> None:
    refused = unrecorded_model_call_divergence(
        divergence_policy="fail", host="h:1", method="post"
    )
    assert refused["kind"] == UNRECORDED_MODEL_CALL and refused["host"] == "h:1"
    assert refused["message"].startswith("a POST request to h:1")
    assert "not sent" in refused["message"]
    sent = unrecorded_model_call_divergence(
        divergence_policy="warn", host="h:1", method="post", path="/messages"
    )
    assert "sent live (--permissive)" in sent["message"] and "(/messages)" in sent["message"]


# ── Anthropic Messages (stand-in SDK) ────────────────────────────────────────

#: Appended to the stand-in's ``anthropic/resources/messages.py``: the test's oracle below the
#: capture hook and the replay dispatcher (both wrap whatever ``Messages.create`` is when they
#: install), and ``reach_below``, a request straight into the stand-in that no replay seam sees.
_STANDIN_ORACLE = """

import ctypes as _ctypes

_libc = _ctypes.CDLL(None, use_errno=True)
_libc.fopen.restype = _ctypes.c_void_p
_libc.fopen.argtypes = [_ctypes.c_char_p, _ctypes.c_char_p]
_libc.fputs.argtypes = [_ctypes.c_char_p, _ctypes.c_void_p]
_libc.fclose.argtypes = [_ctypes.c_void_p]


def _oracle(line):
    fh = _libc.fopen(os.fsencode(os.environ["XA_HITS"]), b"a")
    if not fh:
        raise OSError("cannot open the oracle log")
    _libc.fputs((line + "\\n").encode(), fh)
    _libc.fclose(fh)


_create = Messages.create


def _logged_create(self, **kwargs):
    _oracle(f"{os.environ['XL_PHASE']} standin create {kwargs['messages'][-1]['content']}")
    return _create(self, **kwargs)


Messages.create = _logged_create


def reach_below(**kwargs):
    return _logged_create(Messages(), **kwargs)
"""

ANTHROPIC_AGENT = r'''
import json, os
import httpx, anthropic
from anthropic.resources import messages as standin

client = anthropic.Anthropic()
common = {"model": "claude-x", "max_tokens": 16}
replies = [client.messages.create(**common, messages=[{"role": "user", "content": p}])
           for p in ("q1", "q2")]
extra = {**common, "messages": [{"role": "user", "content": "extra"}]}
how = os.environ.get("XA_EXTRA", "")
if how == "httpx":
    # One more request below the SDK, through an httpx client, to the provider's host.
    def handler(request):
        standin._oracle(f"{os.environ['XL_PHASE']} httpx {request.method} "
                        f"{request.url.host}{request.url.path}")
        return httpx.Response(200, json={"content": [{"type": "text", "text": "LIVE"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        http.post("https://api.anthropic.com/v1/messages", json=extra)
elif how == "standin":
    # One more request straight into the stand-in, below the replaced Messages.create.
    standin.reach_below(**extra)
print("answers:", [b.text for r in replies for b in r.content])
'''


def _anthropic_replies(prefix: str) -> str:
    return json.dumps([
        {"id": f"msg_{n}", "model": "claude-x", "stop_reason": "end_turn",
         "content": [{"type": "text", "text": f"{prefix}:{q}"}]}
        for n, q in enumerate(("q1", "q2", "extra"))
    ])


@pytest.fixture
def anthropic_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    fake = write_fake_anthropic(tmp_path / "fake_sdk")
    messages = fake / "anthropic" / "resources" / "messages.py"
    messages.write_text(messages.read_text() + _STANDIN_ORACLE)
    agent = tmp_path / "agent.py"
    agent.write_text(ANTHROPIC_AGENT, encoding="utf-8")
    for var in ("FORCE_COLOR", "COLORTERM", "XA_EXTRA", "XL_PHASE", "FAKE_ANTHROPIC_CANNED"):
        monkeypatch.delenv(var, raising=False)
    inherited = os.environ.get("PYTHONPATH")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(fake), inherited])))
    hits = tmp_path / "hits.log"
    monkeypatch.setenv("XA_HITS", str(hits))
    monkeypatch.chdir(tmp_path)
    return {"agent": agent, "hits": hits, "runs": tmp_path / "runs",
            "replays": tmp_path / "replays"}


def _anthropic_capture(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XL_PHASE", "capture")
    monkeypatch.setenv("FAKE_ANTHROPIC_CANNED", _anthropic_replies("capture-answer"))
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    capsules = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    assert len(capsules) == 1, result.output
    assert _hits(env) == ["capture standin create q1", "capture standin create q2"]
    env["hits"].unlink()
    records = [
        json.loads(line)
        for line in (capsules[0] / "model-calls.jsonl").read_text().splitlines()
        if line.strip()
    ]
    assert [r.get("gen_ai.system") for r in records] == ["anthropic", "anthropic"]
    # The Anthropic hook records no endpoint: the capsule names no host for these calls.
    assert {model_host(r.get("endpoint")) for r in records} == {None}
    # At replay the stand-in answers a canary: a reply that reached it would show.
    monkeypatch.setenv("FAKE_ANTHROPIC_CANNED", _anthropic_replies("LIVE"))
    return capsules[0]


def test_the_anthropic_capsule_without_the_extra_request_is_faithful(
    anthropic_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _anthropic_capture(anthropic_env, monkeypatch)
    result, doc = _replay(anthropic_env, monkeypatch, capsule, "replay", "--require-faithful")
    assert _hits(anthropic_env) == []  # both replies served from the capsule
    assert result.exit_code == 0, (result.output, doc)
    assert doc["fidelity"]["verdict"] == "faithful", doc["fidelity"]
    assert doc["model_calls_mocked"] == 2
    assert doc["replay_contract"]["model_calls_live"] == 0


def test_an_extra_anthropic_request_below_the_sdk_over_httpx_is_refused(
    anthropic_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The capsule names no Anthropic host, so the URL registry names it: a POST the
    registry classifies as ``anthropic``, in a capsule that recorded ``anthropic`` calls."""
    capsule = _anthropic_capture(anthropic_env, monkeypatch)
    monkeypatch.setenv("XA_EXTRA", "httpx")
    result, doc = _replay(
        anthropic_env, monkeypatch, capsule, "replay-httpx", "--require-faithful"
    )
    assert _hits(anthropic_env) == []
    assert doc["model_calls_mocked"] == 2
    contract = doc["replay_contract"]
    assert contract["model_calls_unconsumed"] == 0
    assert contract["model_calls_live"] == 0
    assert _kinds(doc) == [UNRECORDED_MODEL_CALL]
    assert doc["status"] == "failure"
    assert doc["fidelity"]["verdict"] != "faithful"
    assert result.exit_code == 4, result.output


def test_an_in_process_standin_with_no_io_is_part_of_the_workload_not_a_model_call(
    anthropic_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both replies served, one more call goes below the replaced ``Messages.create`` into a
    stand-in that answers in process with no I/O at all.

    Nothing leaves the process, so there is no model request to count and nothing any observer
    could see: the call is the workload's own code, not a live model call. (A request that DOES
    leave the process is another matter: the fidelity S16 control sends one over a loopback
    socket, which the network observer counts and which makes the replay diverge; a native
    transport such as ``grpcio`` is reported as a ``network_observation_gaps`` entry.) This pins
    the rule that an in-process stand-in is not counted, so the engine does not start treating
    arbitrary in-process calls as live. The precondition failures below are not
    ``AssertionError``, so a broken set-up fails this test instead of passing it."""
    capsule = _anthropic_capture(anthropic_env, monkeypatch)
    monkeypatch.setenv("XA_EXTRA", "standin")
    _, doc = _replay(anthropic_env, monkeypatch, capsule, "replay-standin")
    if _hits(anthropic_env) != ["replay-standin standin create extra"]:
        raise RuntimeError(f"the extra request did not run as set up: {_hits(anthropic_env)}")
    if doc["model_calls_mocked"] != 2 or doc["replay_contract"]["model_calls_unconsumed"]:
        raise RuntimeError(f"the recorded replies were not both served: {doc}")
    contract = doc["replay_contract"]
    assert contract["model_calls_live"] == 0
    assert contract["network_connections_live"] == 0
    assert "network_observation_gaps" not in contract
    assert _kinds(doc) == []
