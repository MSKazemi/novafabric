"""Installed provider SDKs against a loopback provider: capture, mocked replay, refusals.

Two SDK shapes are pinned: the ``openai`` SDK pointed at an OpenAI-compatible server by
``base_url``, and the ``google-genai`` SDK speaking Gemini REST. Exchanges and the
served / refused / not-tested matrix are in ``tests/fixtures/provider-conformance/``.

The provider runs in this process (:mod:`_loopback_provider`), so "nothing went live" is
what the server saw, not what the replay report says. Every payload is synthetic: passing
here says nothing about a vendor's production API.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from _loopback_provider import (
    FIXTURES,
    GEMINI_AGENT_SOURCE,
    GEMINI_LOOPBACK_REGISTRY,
    OPENAI_AGENT_SOURCE,
    LoopbackProvider,
    load_exchanges,
)
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair

runner = CliRunner()

#: Fake keys, built from two pieces so no scanner reads them as real ones.
OPENAI_KEY = "sk-" + "fx-not-a-real-key-000000000000000000000000"
GEMINI_KEY = "AIza" + "FxNotARealKey0000000000000000000000"

WIRE_RESPONSE = "io.novafabric.wire.response"
WIRE_REQUEST = "io.novafabric.wire.request"
RECORD_ROLE = "io.novafabric.record_role"
NOT_RECORDED = "io.novafabric.response_not_recorded"

#: Ambient settings that would change what an SDK sends, or where.
_AMBIENT = (
    "GOOGLE_API_KEY", "GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL", "GOOGLE_GENAI_USE_VERTEXAI",
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID",
    "NOVA_CAPTURE_LEVEL", "NOVAFABRIC_CAPTURE_WIRE_RESPONSES", "NOVAFABRIC_URL_REGISTRY",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
    "FORCE_COLOR", "COLORTERM",
)


@dataclass
class Run:
    """One ``nova capture`` of an SDK workload, and everything needed to replay it."""

    directory: Path
    provider: LoopbackProvider
    env: dict[str, str]
    agent: Path
    capsule: Path
    observed: list[Any]
    requests: list[dict[str, Any]]

    @property
    def records(self) -> list[dict[str, Any]]:
        path = self.capsule / "model-calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


@dataclass
class Replay:
    exit_code: int
    output: str
    result: dict[str, Any]
    observed: list[Any] | None
    #: Requests that reached the provider during the replay -- the independent live count.
    live: list[dict[str, Any]]


def _apply(mp: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for name in _AMBIENT:
        mp.delenv(name, raising=False)
    mp.setenv("NO_PROXY", "127.0.0.1,localhost")
    for name, value in env.items():
        mp.setenv(name, value)


def _capture(
    directory: Path, provider: LoopbackProvider, source: str, fixture: str,
    plan: list[dict[str, Any]], exchanges: list[str], *, key: str,
    registry: bool = False, level: str | None = None,
) -> Run:
    agent = directory / "agent.py"
    agent.write_text(source, encoding="utf-8")
    env = {
        "PROVIDER_URL": provider.base_url,
        "PROVIDER_API_KEY": key,
        "AGENT_PLAN": json.dumps(plan),
        "AGENT_OUT": str(directory / "out.json"),
        "AGENT_OUTSIDE": str(directory / "outside.log"),
        "AGENT_TOOL_LOG": str(directory / "tools.log"),
    }
    if registry:
        path = directory / "url_registry.yaml"
        path.write_text(GEMINI_LOOPBACK_REGISTRY, encoding="utf-8")
        env["NOVAFABRIC_URL_REGISTRY"] = str(path)
    if level:
        env["NOVA_CAPTURE_LEVEL"] = level
    known = load_exchanges(fixture)
    provider.queue([known[name] for name in exchanges])
    with pytest.MonkeyPatch.context() as mp:
        _apply(mp, env)
        result = runner.invoke(
            app,
            ["capture", "--output-dir", str(directory / "runs"), sys.executable, str(agent)],
        )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in (directory / "runs").iterdir() if (p / "capsule.yaml").exists()]
    out = directory / "out.json"
    observed = json.loads(out.read_text())
    out.unlink()
    return Run(directory, provider, env, agent, capsule, observed, list(provider.requests))


def _replay(
    run: Run, into: Path, *, plan: list[dict[str, Any]] | None = None,
    healthy: tuple[tuple[str, str], ...] = (), flags: tuple[str, ...] = (),
) -> Replay:
    """Replay *run*. The provider has nothing queued unless *healthy* names exchanges."""
    env = dict(run.env)
    if plan is not None:
        env["AGENT_PLAN"] = json.dumps(plan)
    run.provider.queue([load_exchanges(fixture)[name] for fixture, name in healthy])
    with pytest.MonkeyPatch.context() as mp:
        _apply(mp, env)
        result = runner.invoke(app, ["replay", str(run.capsule), "-o", str(into), *flags])
    (replay_dir,) = list(into.iterdir())
    out = Path(env["AGENT_OUT"])
    observed = json.loads(out.read_text()) if out.exists() else None
    out.unlink(missing_ok=True)
    return Replay(
        result.exit_code,
        result.output,
        yaml.safe_load((replay_dir / "replay_result.yaml").read_text()),
        observed,
        list(run.provider.requests),
    )


def _assert_served(run: Run, replay: Replay, *, model_calls: int) -> None:
    assert replay.live == [], "the provider was reached during mocked replay"
    assert replay.exit_code == 0, (replay.output, replay.result)
    assert replay.observed == run.observed
    assert replay.result["status"] == "success"
    assert replay.result["model_calls_mocked"] == model_calls
    assert replay.result["model_calls_available"] == model_calls
    assert replay.result["replay_contract"]["model_calls_live"] == 0
    assert replay.result["replay_contract"]["network_connections_live"] == 0
    assert not Path(run.env["AGENT_OUTSIDE"]).exists(), "the workload tried an external host"


def _divergences(replay: Replay) -> list[str]:
    return [d["kind"] for d in replay.result["replay_contract"]["divergences"]]


def _assert_faithful(run: Run, replay: Replay, *, model_calls: int) -> None:
    _assert_served(run, replay, model_calls=model_calls)
    assert replay.result["fidelity"]["verdict"] == "faithful"


def _assert_only_the_unanswered_tool_is_open(replay: Replay, tool: str) -> None:
    """The workload was asked for *tool* and never answered: replay cannot tell whether it
    ran, and nothing else keeps this replay from being ``faithful``."""
    assert replay.result["replay_contract"]["tool_calls_undeclared"] == [
        {"tool_name": tool, "outcome": "not_known", "count": 1}
    ]
    fidelity = replay.result["fidelity"]
    assert fidelity["verdict"] == "not_compared"
    assert repr(tool) in fidelity["reason"]
    assert [c["name"] for c in fidelity["checks"] if c["equal"] is False] == []


def _assert_no_key_in(key: str, *roots: Path) -> None:
    files = [path for root in roots for path in root.rglob("*") if path.is_file()]
    assert files, "nothing was scanned"
    leaked = [str(path) for path in files if key.encode() in path.read_bytes()]
    assert leaked == []


def _sent(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: request[k] for k in ("method", "path", "body")} for request in requests]


def _pinned(fixture: str, names: list[str]) -> list[dict[str, Any]]:
    known = load_exchanges(fixture)
    return [known[name]["request"] for name in names]


# ── OpenAI-compatible server, through the openai SDK ─────────────────────────

OPENAI_EXCHANGES = ["chat", "stream", "tool_call", "rate_limited", "after_retry"]
OPENAI_PLAN = [
    {"op": "chat", "prompt": "plain"},
    {"op": "stream", "prompt": "stream"},
    {"op": "tool", "prompt": "tool"},
    {"op": "retry", "prompt": "retry"},
]


@pytest.fixture(scope="module")
def provider() -> Iterator[LoopbackProvider]:
    with LoopbackProvider() as running:
        yield running


@pytest.fixture(scope="module")
def openai_run(
    tmp_path_factory: pytest.TempPathFactory, provider: LoopbackProvider,
) -> Run:
    pytest.importorskip("openai")
    return _capture(
        tmp_path_factory.mktemp("openai"), provider, OPENAI_AGENT_SOURCE, "openai-compatible",
        OPENAI_PLAN, OPENAI_EXCHANGES, key=OPENAI_KEY,
    )


def test_openai_compatible_requests_match_the_pinned_contract(openai_run: Run) -> None:
    assert _sent(openai_run.requests) == _pinned("openai-compatible", OPENAI_EXCHANGES)
    # Positive control for the redaction checks below: the key really was sent.
    assert {r["headers"]["authorization"] for r in openai_run.requests} == {
        f"Bearer {OPENAI_KEY}"
    }


def test_openai_compatible_records_keep_model_identity_and_the_observed_endpoint(
    openai_run: Run,
) -> None:
    records = openai_run.records
    assert len(records) == len(OPENAI_PLAN)  # the retried 429 is not a second model call
    for record in records:
        assert record["gen_ai.request.model"] == "mistral-small-latest"
        assert record["gen_ai.response.model"] == "mistral-small-2506"
        # The client family, not a vendor claim: the host is what names the server.
        assert record["gen_ai.system"] == "openai"
        assert record["endpoint"] == f"{openai_run.provider.base_url}/openai-compatible/v1/"
        assert record["status"] == "success"
    assert [r.get("gen_ai.response.finish_reasons") for r in records] == [
        ["stop"], ["stop"], ["tool_calls"], ["stop"]
    ]


def test_openai_compatible_replay_serves_every_call_without_reaching_the_provider(
    openai_run: Run, tmp_path: Path,
) -> None:
    assert [step.get("text") for step in openai_run.observed] == [
        "Bonjour.", "Bonjour.", None, "Second try."
    ]
    assert openai_run.observed[2]["tool_calls"] == [
        ["call_fx_1", "get_weather", {"city": "Paris"}]
    ]
    replay = _replay(openai_run, tmp_path / "replays")
    _assert_served(openai_run, replay, model_calls=len(OPENAI_PLAN))
    _assert_only_the_unanswered_tool_is_open(replay, "get_weather")
    _assert_no_key_in(OPENAI_KEY, openai_run.capsule, tmp_path / "replays")


OPENAI_MORE_EXCHANGES = ["async_chat", "async_stream", "async_tool", "server_error", "cut_stream"]
OPENAI_MORE_PLAN = [
    {"op": "async_chat", "prompt": "async plain"},
    {"op": "async_stream", "prompt": "async stream"},
    {"op": "async_tool", "prompt": "async tool"},
    {"op": "chat", "prompt": "boom", "catch": True},
    {"op": "stream", "prompt": "cut", "catch": True},
]
ONE_CHAT = [{"op": "chat", "prompt": "plain"}]


def _openai(
    directory: Path, provider: LoopbackProvider, plan: list[dict[str, Any]], exchanges: list[str],
) -> Run:
    pytest.importorskip("openai")
    return _capture(
        directory, provider, OPENAI_AGENT_SOURCE, "openai-compatible", plan, exchanges,
        key=OPENAI_KEY,
    )


@pytest.fixture(scope="module")
def openai_more_run(
    tmp_path_factory: pytest.TempPathFactory, provider: LoopbackProvider,
) -> Run:
    return _openai(
        tmp_path_factory.mktemp("openai-more"), provider, OPENAI_MORE_PLAN, OPENAI_MORE_EXCHANGES
    )


@pytest.fixture(scope="module")
def one_chat_run(
    tmp_path_factory: pytest.TempPathFactory, provider: LoopbackProvider,
) -> Run:
    return _openai(tmp_path_factory.mktemp("openai-one"), provider, ONE_CHAT, ["chat"])


def test_openai_compatible_async_and_failed_calls_are_recorded_and_served(
    openai_more_run: Run, tmp_path: Path,
) -> None:
    run = openai_more_run
    assert _sent(run.requests) == _pinned("openai-compatible", OPENAI_MORE_EXCHANGES)
    chat, stream, tool, failed, cut = run.observed
    assert chat["text"] == stream["text"] == "Bonjour."
    assert stream["finish"] == ["stop"]
    assert tool["tool_calls"] == [["call_fx_1", "get_weather", {"city": "Paris"}]]
    assert failed == {"error": "InternalServerError", "status": 500}
    # What arrived before the break, and no finish reason: not a short, complete reply.
    assert cut["text"] == "Bon" and cut["finish"] == []
    assert cut["error"] == "APIConnectionError"

    calls = [r for r in run.records if r["extensions"].get(RECORD_ROLE) != "transport"]
    assert [r["status"] for r in calls] == ["success"] * 3 + ["error"] * 2
    assert {r["gen_ai.request.model"] for r in calls} == {"mistral-small-latest"}

    replay = _replay(run, tmp_path / "replays")
    _assert_served(run, replay, model_calls=len(OPENAI_MORE_PLAN))
    _assert_only_the_unanswered_tool_is_open(replay, "get_weather")
    _assert_no_key_in(OPENAI_KEY, run.capsule, tmp_path / "replays")


def test_openai_compatible_a_changed_request_is_diverged_and_not_sent(
    one_chat_run: Run, tmp_path: Path,
) -> None:
    """The SDK surface serves the recorded reply by position and fails the replay for the
    changed request; the generic wire surface (Gemini, below) raises instead."""
    replay = _replay(
        one_chat_run, tmp_path / "replays",
        plan=[{"op": "chat", "prompt": "a different question", "catch": True}],
        healthy=(("openai-compatible", "chat"),),
    )
    assert replay.live == []
    assert replay.exit_code != 0
    assert replay.result["status"] == "failure"
    assert replay.observed == one_chat_run.observed
    assert _divergences(replay) == ["model_request_mismatch"]
    assert replay.result["fidelity"]["verdict"] == "diverged"


def test_openai_compatible_a_duplicate_call_is_refused_not_sent(
    one_chat_run: Run, tmp_path: Path,
) -> None:
    replay = _replay(
        one_chat_run, tmp_path / "replays",
        plan=[*ONE_CHAT, {**ONE_CHAT[0], "catch": True}],
        healthy=(("openai-compatible", "chat"),),
    )
    assert replay.live == []
    assert replay.exit_code != 0
    assert replay.observed == [
        *one_chat_run.observed, {"error": "ReplayQueueExhaustedError", "status": None}
    ]
    assert _divergences(replay) == ["model_queue_exhausted"]
    assert replay.result["fidelity"]["verdict"] == "diverged"


def test_openai_compatible_an_unsupported_method_is_refused_not_sent(
    provider: LoopbackProvider, tmp_path: Path,
) -> None:
    """``completions.create`` is not a surface replay serves, and on a custom base URL the
    capsule holds no record of it either. The chat call beside it is still served."""
    plan = [*ONE_CHAT, {"op": "legacy", "prompt": "legacy", "catch": True}]
    exchanges = ["chat", "legacy_completion"]
    run = _openai(tmp_path, provider, plan, exchanges)
    assert _sent(run.requests) == _pinned("openai-compatible", exchanges)
    assert run.observed[1] == {"text": "Old shape.", "model": "mistral-small-2506"}
    replay = _replay(
        run, tmp_path / "replays", healthy=(("openai-compatible", "legacy_completion"),)
    )
    assert len(run.records) == 1
    assert replay.live == []
    assert replay.exit_code != 0
    assert replay.observed == [
        run.observed[0], {"error": "ReplayUnsupportedSurfaceError", "status": None}
    ]
    assert _divergences(replay) == ["unsupported_surface"]
    assert replay.result["fidelity"]["verdict"] == "diverged"


# ── Gemini REST, through the google-genai SDK ────────────────────────────────

GEMINI_EXCHANGES = [
    "generate", "stream", "function_call", "rate_limited", "after_retry", "server_error",
]
GEMINI_PLAN = [
    {"op": "generate", "prompt": "plain"},
    {"op": "stream", "prompt": "stream"},
    {"op": "tool", "prompt": "tool"},
    {"op": "retry", "prompt": "retry"},
    {"op": "generate", "prompt": "boom", "catch": True},
]
ONE_CALL = [{"op": "generate", "prompt": "plain"}]


def _gemini(
    directory: Path, provider: LoopbackProvider, plan: list[dict[str, Any]],
    exchanges: list[str], *, registry: bool = True, level: str | None = None,
) -> Run:
    pytest.importorskip("google.genai")
    return _capture(
        directory, provider, GEMINI_AGENT_SOURCE, "gemini", plan, exchanges,
        key=GEMINI_KEY, registry=registry, level=level,
    )


@pytest.fixture(scope="module")
def gemini_run(
    tmp_path_factory: pytest.TempPathFactory, provider: LoopbackProvider,
) -> Run:
    return _gemini(tmp_path_factory.mktemp("gemini"), provider, GEMINI_PLAN, GEMINI_EXCHANGES)


@pytest.fixture(scope="module")
def one_call_run(
    tmp_path_factory: pytest.TempPathFactory, provider: LoopbackProvider,
) -> Run:
    return _gemini(tmp_path_factory.mktemp("gemini-one"), provider, ONE_CALL, ["generate"])


@pytest.fixture(scope="module")
def cut_run(
    tmp_path_factory: pytest.TempPathFactory, provider: LoopbackProvider,
) -> Run:
    return _gemini(
        tmp_path_factory.mktemp("gemini-cut"), provider,
        [{"op": "cut", "prompt": "cut", "catch": True}], ["cut_stream"],
    )


def test_gemini_requests_match_the_pinned_contract(gemini_run: Run) -> None:
    assert _sent(gemini_run.requests) == _pinned("gemini", GEMINI_EXCHANGES)
    assert [r["query"] for r in gemini_run.requests] == ["", "alt=sse", "", "", "", ""]
    assert {r["headers"]["x-goog-api-key"] for r in gemini_run.requests} == {GEMINI_KEY}


def test_gemini_records_each_attempt_with_its_recorded_status(gemini_run: Run) -> None:
    records = gemini_run.records
    assert [r["gen_ai.system"] for r in records] == ["gcp.gemini"] * 6
    assert [r["extensions"][WIRE_RESPONSE]["status"] for r in records] == [
        200, 200, 200, 429, 200, 500
    ]
    assert [r["status"] for r in records] == [
        "success", "success", "success", "error", "success", "error"
    ]
    for record, request in zip(records, gemini_run.requests, strict=True):
        assert record["extensions"][WIRE_REQUEST]["path"] == request["path"]
        assert record["endpoint"].startswith(gemini_run.provider.base_url)
    # The returned model is preserved in the recorded reply, whatever the gen_ai fields say.
    reply = json.loads("".join(records[0]["extensions"][WIRE_RESPONSE]["chunks"]))
    assert reply["modelVersion"] == "gemini-fx-001"


def test_gemini_replay_serves_every_call_without_reaching_the_provider(
    gemini_run: Run, tmp_path: Path,
) -> None:
    first, stream, tool, retried, failed = gemini_run.observed
    assert first["text"] == "Bonjour." and first["model"] == "gemini-fx-001"
    assert stream == {"parts": ["Bon", "jour."]}
    assert tool["function_call"] == ["get_weather", {"city": "Paris"}]
    assert retried["text"] == "Second try."
    assert failed == {"error": "ServerError", "status": 500}
    replay = _replay(gemini_run, tmp_path / "replays")
    _assert_served(gemini_run, replay, model_calls=6)
    _assert_only_the_unanswered_tool_is_open(replay, "get_weather")
    _assert_no_key_in(GEMINI_KEY, gemini_run.capsule, tmp_path / "replays")


def test_gemini_a_changed_request_is_refused_not_sent(
    one_call_run: Run, tmp_path: Path,
) -> None:
    replay = _replay(
        one_call_run, tmp_path / "replays",
        plan=[{"op": "generate", "prompt": "a different question", "catch": True}],
        healthy=(("gemini", "generate"),),
    )
    assert replay.live == []
    assert replay.exit_code != 0
    assert replay.result["status"] == "failure"
    assert replay.observed == [{"error": "ReplayWireRequestMismatchError", "status": None}]
    contract = replay.result["replay_contract"]
    assert [d["kind"] for d in contract["divergences"]] == [
        "wire_request_mismatch", "model_calls_unconsumed"
    ]
    assert replay.result["fidelity"]["verdict"] == "diverged"


def test_gemini_a_duplicate_call_is_refused_not_sent(
    one_call_run: Run, tmp_path: Path,
) -> None:
    replay = _replay(
        one_call_run, tmp_path / "replays",
        plan=[*ONE_CALL, {**ONE_CALL[0], "catch": True}],
        healthy=(("gemini", "generate"),),
    )
    assert replay.live == []
    assert replay.exit_code != 0
    assert replay.observed == [
        *one_call_run.observed, {"error": "ReplayQueueExhaustedError", "status": None}
    ]
    assert [d["kind"] for d in replay.result["replay_contract"]["divergences"]] == [
        "model_queue_exhausted"
    ]
    assert replay.result["fidelity"]["verdict"] == "diverged"


def test_gemini_a_cut_stream_is_not_served(cut_run: Run, tmp_path: Path) -> None:
    assert cut_run.observed == [
        {"parts": ["Bon"], "error": "RemoteProtocolError", "status": None}
    ]
    (record,) = cut_run.records
    assert WIRE_RESPONSE not in record["extensions"]
    assert "RemoteProtocolError" in record["extensions"][NOT_RECORDED]
    replay = _replay(cut_run, tmp_path / "replays", healthy=(("gemini", "cut_stream"),))
    assert replay.live == []
    assert replay.observed is None  # refused before the workload ran
    assert replay.exit_code != 0
    assert replay.result["error"]["type"] == "ModelSurfaceNotServable"
    assert replay.result["model_calls_not_servable"] == 1


def test_gemini_a_cut_stream_is_recorded_as_an_error(cut_run: Run) -> None:
    (record,) = cut_run.records
    assert record["status"] == "error"


def test_gemini_records_name_the_model_and_usage(gemini_run: Run) -> None:
    records = gemini_run.records
    assert [r["gen_ai.request.model"] for r in records] == ["gemini-fx"] * 6
    for record in (records[0], records[1]):  # generate_content and its streamed form
        assert record["gen_ai.response.model"] == "gemini-fx-001"
        assert record["gen_ai.usage.input_tokens"] == 7
        assert record["gen_ai.usage.output_tokens"] == 3
        assert record["nova.usage"] == {
            "input_tokens": 7, "output_tokens": 3, "total_tokens": 10}
    # The 429 and the 500 reported no usage.
    assert records[3]["nova.usage"] == records[5]["nova.usage"] == {}


def test_gemini_on_an_unregistered_base_url_is_never_reported_faithful(
    provider: LoopbackProvider, tmp_path: Path,
) -> None:
    """Without a registry entry nothing is recorded, so there is no answer to serve: the
    call is refused and not sent. Under --permissive it is sent, the provider answers and
    the workload succeeds, and the verdict still must not say faithful."""
    run = _gemini(tmp_path, provider, ONE_CALL, ["generate"], registry=False)
    assert run.records == []
    refused = _replay(run, tmp_path / "refused")
    assert refused.live == []
    assert refused.observed is None
    assert refused.exit_code != 0
    assert [d["kind"] for d in refused.result["replay_contract"]["divergences"]] == [
        "unrecorded_model_call"
    ]
    assert refused.result["fidelity"]["verdict"] == "diverged"

    replay = _replay(
        run, tmp_path / "replays", healthy=(("gemini", "generate"),), flags=("--permissive",)
    )
    assert len(replay.live) == 1
    assert replay.observed == run.observed
    assert replay.result["model_calls_mocked"] == 0
    assert replay.result["replay_contract"]["network_connections_live"] == 1
    assert replay.result["fidelity"]["verdict"] == "diverged"


@pytest.mark.parametrize("level", [None, "forensic"])
def test_gemini_async_is_served_only_when_captured_at_forensic(
    provider: LoopbackProvider, tmp_path: Path, level: str | None,
) -> None:
    pytest.importorskip("aiohttp")  # what google-genai sends async requests with
    plan = [{"op": "async", "prompt": "plain"}]
    run = _gemini(tmp_path, provider, plan, ["generate"], level=level)
    (record,) = run.records
    replay = _replay(run, tmp_path / "replays")
    assert replay.live == []
    if level is None:
        assert record["extensions"][NOT_RECORDED] == "aiohttp responses are not recorded"
        assert replay.observed is None
        assert replay.result["error"]["type"] == "ModelSurfaceNotServable"
    else:
        _assert_faithful(run, replay, model_calls=1)


def test_gemini_async_stream_and_tool_calls_are_served_at_forensic(
    provider: LoopbackProvider, tmp_path: Path,
) -> None:
    pytest.importorskip("aiohttp")
    exchanges = ["async_stream", "async_function_call"]
    run = _gemini(
        tmp_path, provider,
        [{"op": "async_stream", "prompt": "async stream"},
         {"op": "async_tool", "prompt": "async tool"}],
        exchanges, level="forensic",
    )
    assert _sent(run.requests) == _pinned("gemini", exchanges)
    stream, tool = run.observed
    assert stream == {"parts": ["Bon", "jour."]}
    assert tool["function_call"] == ["get_weather", {"city": "Paris"}]
    replay = _replay(run, tmp_path / "replays")
    _assert_served(run, replay, model_calls=2)
    _assert_only_the_unanswered_tool_is_open(replay, "get_weather")
    _assert_no_key_in(GEMINI_KEY, run.capsule, tmp_path / "replays")


# ── a tool body the workload really has ──────────────────────────────────────
#
# The workload's own ``get_weather`` writes one line to ``AGENT_TOOL_LOG`` each time its
# body runs. NovaFabric writes nothing there, so the file says what ran live whatever the
# replay report says, as the provider's request log does for model calls.

TOOL_LOOP = {
    "openai-compatible": ["tool_call", "tool_result"],
    "gemini": ["function_call", "function_result"],
}
TOOL_RAN = "get_weather Paris\n"


def _tool_loop(
    directory: Path, provider: LoopbackProvider, surface: str, *, declared: bool,
    level: str | None = None,
) -> Run:
    """Capture: the model asks for ``get_weather``, the workload runs it and sends the
    result back, the model answers. *declared*: the function is a ``record.tool``."""
    plan = [{"op": "tool_loop", "prompt": "tool", "declared": declared, "catch": True}]
    exchanges = TOOL_LOOP[surface]
    if surface == "gemini":
        run = _gemini(directory, provider, plan, exchanges, level=level)
    else:
        pytest.importorskip("openai")
        run = _capture(
            directory, provider, OPENAI_AGENT_SOURCE, surface, plan, exchanges,
            key=OPENAI_KEY, level=level,
        )
    # Positive control: the body ran once, and its result went back to the provider.
    assert _sent(run.requests) == _pinned(surface, exchanges)
    assert run.observed == [{"text": "Sunny in Paris."}]
    assert _tool_runs(run) == TOOL_RAN
    Path(run.env["AGENT_TOOL_LOG"]).unlink()
    return run


def _tool_runs(run: Run) -> str:
    path = Path(run.env["AGENT_TOOL_LOG"])
    return path.read_text() if path.exists() else ""


@pytest.mark.parametrize("surface", list(TOOL_LOOP))
def test_a_declared_tool_is_served_and_its_body_does_not_run(
    provider: LoopbackProvider, tmp_path: Path, surface: str,
) -> None:
    run = _tool_loop(tmp_path, provider, surface, declared=True, level="forensic")
    replay = _replay(run, tmp_path / "replays")
    assert _tool_runs(run) == "", "the tool body ran during mocked replay"
    _assert_served(run, replay, model_calls=2)
    # Not ``faithful``: the file the body wrote at capture is not written again, and a
    # served result does not stand in for comparing it. Nothing else is open.
    fidelity = replay.result["fidelity"]
    assert fidelity["verdict"] == "not_compared"
    checks = {c["name"]: c for c in fidelity["checks"]}
    assert [n for n, c in checks.items() if c["equal"] is False] == []
    assert checks["file_effects"]["equal"] is None
    assert checks["file_effects"]["uncompared_files"] == 1
    assert "a served tool result may explain that" in checks["file_effects"]["note"]
    assert replay.result["tool_calls_mocked"] == 1
    assert replay.result["tool_calls_live"] == 0
    assert "tool_calls_undeclared" not in replay.result["replay_contract"]


@pytest.mark.parametrize("surface", list(TOOL_LOOP))
def test_an_undeclared_tool_runs_live_and_the_replay_is_never_faithful(
    provider: LoopbackProvider, tmp_path: Path, surface: str,
) -> None:
    """The limit of the zero above: replay serves only declared tools. This also shows the
    tool log is written during a replay, so an empty one means something."""
    run = _tool_loop(tmp_path, provider, surface, declared=False)
    replay = _replay(run, tmp_path / "replays")
    assert _tool_runs(run) == TOOL_RAN
    _assert_served(run, replay, model_calls=2)  # the model calls are still not live
    assert replay.result["replay_contract"]["tool_calls_undeclared"] == [
        {"tool_name": "get_weather", "outcome": "ran_live", "count": 1}
    ]
    assert replay.result["fidelity"]["verdict"] == "not_compared"


@pytest.mark.parametrize("surface", list(TOOL_LOOP))
def test_a_declared_tool_without_a_recorded_result_is_refused_not_run(
    provider: LoopbackProvider, tmp_path: Path, surface: str,
) -> None:
    """At the default capture level only digests of the result are kept."""
    run = _tool_loop(tmp_path, provider, surface, declared=True)
    replay = _replay(run, tmp_path / "replays")
    assert _tool_runs(run) == "", "the tool body ran during mocked replay"
    assert replay.live == []
    assert replay.exit_code != 0
    assert replay.observed == [{"error": "ReplayToolRecordNotServableError", "status": None}]
    assert "tool_result_not_servable" in _divergences(replay)
    assert replay.result["fidelity"]["verdict"] == "diverged"


@pytest.mark.parametrize(("surface", "refused"), [("openai-compatible", True), ("gemini", False)])
def test_refuse_undeclared_stops_the_tool_only_on_the_sdk_surface(
    provider: LoopbackProvider, tmp_path: Path, surface: str, refused: bool,
) -> None:
    """``--refuse-undeclared`` covers the OpenAI and Anthropic SDKs. A Gemini reply is
    served as wire bytes, so there the body still runs, and is named."""
    run = _tool_loop(tmp_path, provider, surface, declared=False)
    replay = _replay(run, tmp_path / "replays", flags=("--refuse-undeclared",))
    assert replay.live == []
    if refused:
        assert _tool_runs(run) == ""
        assert replay.exit_code == 2, replay.output
        assert replay.result["error"]["type"] == "UndeclaredToolRefused"
    else:
        assert _tool_runs(run) == TOOL_RAN
        assert replay.result["replay_contract"]["tool_calls_undeclared"] == [
            {"tool_name": "get_weather", "outcome": "ran_live", "count": 1}
        ]
        assert replay.result["fidelity"]["verdict"] == "not_compared"


# ── the capsule, sealed, exported and altered ────────────────────────────────


def _edited_zip(source: Path, target: Path, member: str, old: bytes, new: bytes) -> Path:
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(target, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == member:
                assert old in data, "nothing to alter"
                data = data.replace(old, new)
            dst.writestr(name, data)
    return target


@pytest.mark.parametrize("surface", ["openai-compatible", "gemini"])
def test_a_sealed_provider_capsule_verifies_offline_and_an_altered_one_does_not(
    provider: LoopbackProvider, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, surface: str,
) -> None:
    home = tmp_path / "nova-home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    init = runner.invoke(app, ["seal", "init", "--home", str(home)])
    assert init.exit_code == 0, init.output
    work = tmp_path / "work"
    work.mkdir()
    if surface == "gemini":
        run = _gemini(work, provider, ONE_CALL, ["generate"])
    else:
        run = _openai(work, provider, ONE_CHAT, ["chat"])
    assert (run.capsule / ".seal").is_dir()
    for command in ("validate", "verify"):
        done = runner.invoke(app, [command, str(run.capsule)])
        assert done.exit_code == 0, (command, done.output)

    key, _ = generate_keypair(tmp_path / "keys")
    bundle = tmp_path / "evidence.zip"
    done = runner.invoke(app, [
        "export-evidence", str(run.capsule), "--require-seal",
        "--key", str(key), "--output", str(bundle),
    ])
    assert done.exit_code == 0, done.output
    done = runner.invoke(app, ["verify", str(bundle)])
    assert done.exit_code == 0, done.output

    altered = _edited_zip(
        bundle, tmp_path / "altered.zip", "run-capsule/model-calls.jsonl", b"Bonjour.", b"Bonsoir."
    )
    done = runner.invoke(app, ["verify", str(altered)])
    assert done.exit_code == 1, done.output
    assert "model-calls.jsonl" in done.output

    # The same edit in the capsule: neither verified, nor replayed as if it were recorded.
    calls = run.capsule / "model-calls.jsonl"
    calls.write_bytes(calls.read_bytes().replace(b"Bonjour.", b"Bonsoir."))
    assert runner.invoke(app, ["verify", str(run.capsule)]).exit_code == 1
    replay = _replay(run, tmp_path / "replays")
    assert replay.live == []
    assert replay.observed is None, "the workload ran on an altered capsule"
    assert replay.exit_code != 0
    assert replay.result["error"]["type"] == "CapsuleSealInvalid"


# ── the oracle and the matrix ────────────────────────────────────────────────


def test_the_workload_guard_refuses_and_logs_an_external_host(tmp_path: Path) -> None:
    """Negative control: ``AGENT_OUTSIDE`` staying absent means something only if the
    guard that writes it works."""
    prelude = OPENAI_AGENT_SOURCE.split("\nimport openai\n")[0]
    outside = tmp_path / "outside.log"
    done = subprocess.run(
        [sys.executable, "-c",
         prelude + "\nimport socket\nsocket.getaddrinfo('provider.invalid', 443)\n"],
        env={**os.environ, "AGENT_OUTSIDE": str(outside), "PROVIDER_URL": "",
             "PROVIDER_API_KEY": "", "AGENT_PLAN": "[]"},
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert done.returncode != 0
    assert "external network refused by the test" in done.stderr
    assert outside.read_text() == "socket.getaddrinfo provider.invalid\n"


def test_every_matrix_row_names_a_test_that_exists() -> None:
    contract = json.loads((FIXTURES / "contract.json").read_text(encoding="utf-8"))
    repo = Path(__file__).resolve().parents[2]
    for row in contract["rows"]:
        assert row["result"] in contract["results"], row
        if row["result"] == "not-tested":
            assert row["test"] is None, row
            continue
        path, name = row["test"].split("::")
        source = (repo / path).read_text(encoding="utf-8")
        assert re.search(rf"^def {name}\(", source, re.MULTILINE), row
