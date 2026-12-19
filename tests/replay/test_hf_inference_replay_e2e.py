"""Mocked replay of Hugging Face Inference Providers calls, through the real client.

Each test captures a real agent process (``tests/_hf_agent.py``) that calls
``huggingface_hub.InferenceClient`` / ``AsyncInferenceClient`` over an
``httpx2.MockTransport``, then replays the capsule while the same transport would answer
something else. A faithful replay observes exactly what the capture observed, and the
transport receives no request during it: neither the chat completion nor the Hub lookup an
explicit ``provider=`` makes. The client is the real package; nothing here stubs it.

Skips when ``huggingface_hub`` is not installed (it is not a NovaFabric dependency).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from _hf_agent import write_agent
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("huggingface_hub")
pytest.importorskip("httpx2")

runner = CliRunner()

IDENTITY = "io.novafabric.model_identity"
REPLY_MODEL = "acme/served-x"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    paths = {
        "agent": write_agent(tmp_path),
        "out": tmp_path / "out.json",
        "side": tmp_path / "side.log",
        "runs": tmp_path / "runs",
        "replays": tmp_path / "replays",
    }
    monkeypatch.setenv("AGENT_OUT", str(paths["out"]))
    monkeypatch.setenv("AGENT_SIDE", str(paths["side"]))
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    for var in ("HF_TOKEN", "HF_HUB_OFFLINE", "NOVAFABRIC_CAPTURE_WIRE_RESPONSES", "FORCE_COLOR",
                "COLORTERM", "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    return paths


def _records(capsule: Path) -> list[dict[str, Any]]:
    path = capsule / "model-calls.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _capture(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, plan: list[dict[str, Any]]
) -> tuple[Path, list[dict[str, Any]], list[str]]:
    monkeypatch.setenv("AGENT_PLAN", json.dumps(plan))
    monkeypatch.setenv("HF_CANNED", "capture-answer")
    monkeypatch.setenv("HF_REPLY_MODEL", REPLY_MODEL)
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    captured = json.loads(env["out"].read_text())
    hits = env["side"].read_text().splitlines()
    env["out"].unlink()
    env["side"].unlink()
    return capsule, captured, hits


def _replay(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsule: Path, *args: str
) -> tuple[Any, dict[str, Any], Path, list[dict[str, Any]] | None]:
    monkeypatch.setenv("HF_CANNED", "REPLAY-LIVE-ANSWER")
    result = runner.invoke(app, ["replay", str(capsule), "-o", str(env["replays"]), *args])
    (replay_dir,) = list(env["replays"].iterdir())
    replay = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    replayed = json.loads(env["out"].read_text()) if env["out"].exists() else None
    return result, replay, replay_dir, replayed


def _assert_faithful(
    env: dict[str, Path], result: Any, replay: dict[str, Any],
    captured: list[Any], replayed: list[Any] | None, *, model_calls: int,
) -> None:
    assert result.exit_code == 0, (result.output, replay)
    assert replayed == captured
    assert not env["side"].exists(), (
        "the transport was hit during mocked replay: " + env["side"].read_text()
    )
    assert replay["status"] == "success"
    assert replay["model_calls_mocked"] == replay["model_calls_available"] == model_calls
    assert replay["queues_fully_consumed"] is True
    contract = replay["replay_contract"]
    assert contract["model_calls_live"] == 0
    assert contract["network_connections_live"] == 0
    assert "divergence_reason" not in replay


@pytest.mark.parametrize("variant", ["json", "stream", "async"])
def test_a_real_inference_client_call_round_trips_through_mocked_replay(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, variant: str
) -> None:
    step = {"prompt": "hi", "stream": variant == "stream", "async": variant == "async"}
    capsule, captured, hits = _capture(env, monkeypatch, [step, {**step, "prompt": "again"}])
    assert [c["text"] for c in captured] == ["capture-answer number 1", "capture-answer number 2"]
    assert len([h for h in hits if "router.huggingface.co" in h]) == 2  # the model calls
    assert _hub_lookups(hits) == []  # the default provider asks the Hub no model question

    records = _records(capsule)
    assert [r["gen_ai.system"] for r in records] == ["huggingface", "huggingface"]
    assert all(r["extensions"]["io.novafabric.api_surface"] == "generic-wire" for r in records)

    result, replay, _, replayed = _replay(env, monkeypatch, capsule)
    _assert_faithful(env, result, replay, captured, replayed, model_calls=2)
    # The workload saw the capture's answers, not the ones the transport would give now.
    assert all("REPLAY-LIVE-ANSWER" not in json.dumps(c) for c in replayed or [])


def test_the_reported_model_is_the_one_the_reply_named_in_capture_and_in_replay(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, captured, _ = _capture(
        env, monkeypatch, [{"prompt": "hi"}, {"prompt": "streamed", "stream": True}]
    )
    assert [c["model"] for c in captured] == [REPLY_MODEL, REPLY_MODEL]
    for record in _records(capsule):
        identity = record["extensions"][IDENTITY]
        assert identity["requested_model"] == "acme/tiny"
        assert identity["reported_model"] == REPLY_MODEL  # taken from the reply, not the request
        assert identity["served_provider"] is None  # the reply does not say; never guessed
        assert record["gen_ai.response.model"] == REPLY_MODEL

    result, replay, replay_dir, replayed = _replay(env, monkeypatch, capsule)
    _assert_faithful(env, result, replay, captured, replayed, model_calls=2)
    # What the replay records of the served calls says the same, from the served bytes.
    replay_records = _records(replay_dir)
    assert [r["extensions"][IDENTITY]["reported_model"] for r in replay_records] == [
        REPLY_MODEL, REPLY_MODEL
    ]


def _hub_lookups(lines: list[str]) -> list[str]:
    return [ln for ln in lines if " GET https://huggingface.co/api/models/" in ln]


def test_a_model_lookup_on_the_hub_is_refused_not_sent_during_strict_replay(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    # ``hf-inference`` makes the lookup on every client version observed (1.8.0, 2.1.0, 2.5.0).
    capsule, captured, hits = _capture(
        env, monkeypatch, [{"provider": "hf-inference", "prompt": "hi", "catch": True}]
    )
    assert _hub_lookups(hits), "capture ran the real client: it asked the Hub which provider"
    assert captured[0]["text"] == "capture-answer number 1"

    result, replay, _, replayed = _replay(env, monkeypatch, capsule)
    # The lookup never reached the transport (the mock stands for the network): refused.
    assert not env["side"].exists(), (
        "a request reached the transport during mocked replay: " + env["side"].read_text()
    )
    assert result.exit_code != 0 and replay["status"] == "failure"
    # The refused lookup, and what follows from it: the recorded model call was never made.
    kinds = [d["kind"] for d in replay["replay_contract"]["divergences"]]
    assert kinds == ["hub_lookup_unserved", "model_calls_unconsumed"]
    assert replay["replay_contract"]["model_calls_live"] == 0
    # The workload was told, not silently served something else.
    assert replayed is not None and "error" in replayed[0]


def test_a_permissive_replay_lets_the_hub_lookup_run_and_says_so(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--permissive`` is the user's opt-in to let what no capsule answers run live."""
    capsule, captured, _ = _capture(
        env, monkeypatch, [{"provider": "hf-inference", "prompt": "hi"}]
    )
    result, replay, _, replayed = _replay(env, monkeypatch, capsule, "--permissive")
    assert _hub_lookups(env["side"].read_text().splitlines()), "the lookup ran, as opted into"
    assert [d["kind"] for d in replay["replay_contract"]["divergences"]] == ["hub_lookup_unserved"]
    assert replayed == captured  # the model call itself was still served from the capsule
    assert result.exit_code == 0, (result.output, replay)


def test_a_default_provider_call_makes_no_model_lookup_so_nothing_is_refused(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, captured, hits = _capture(env, monkeypatch, [{"prompt": "hi"}])
    assert _hub_lookups(hits) == []
    result, replay, _, replayed = _replay(env, monkeypatch, capsule)
    _assert_faithful(env, result, replay, captured, replayed, model_calls=1)
    assert replay["replay_contract"].get("divergences", []) == []


def _registry_fetches(lines: list[str]) -> list[str]:
    return [ln for ln in lines if " GET https://huggingface.co/api/agent-harnesses" in ln]


@pytest.mark.parametrize("policy_args", [(), ("--permissive",)], ids=["strict", "permissive"])
@pytest.mark.parametrize("variant", ["json", "async"])
def test_the_clients_background_registry_fetch_never_reaches_the_transport_in_replay(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, variant: str,
    policy_args: tuple[str, ...],
) -> None:
    """A 2.x client fetches ``/api/agent-harnesses`` (best effort, cached in ``HF_HOME``).

    Replay must not send it either, whether or not the client has the answer cached: it
    is answered locally with a 404, reported as informational, and changes no status.
    """
    step = {"prompt": "hi", "async": variant == "async"}
    capsule, captured, hits = _capture(env, monkeypatch, [step])
    if not _registry_fetches(hits):
        pytest.skip("this huggingface_hub (1.x) makes no agent-harness registry fetch")

    # The client's day-long cache lives in HF_HOME: a replay on another machine, or after
    # a day, starts cold, and the client asks again.
    monkeypatch.setenv("HF_HOME", str(tmp_path / "cold-hf-home"))
    result, replay, _, replayed = _replay(env, monkeypatch, capsule, *policy_args)

    _assert_faithful(env, result, replay, captured, replayed, model_calls=1)
    contract = replay["replay_contract"]
    assert contract["side_requests_unserved"] == [{
        "method": "GET", "host": "huggingface.co:443", "path": "/api/agent-harnesses",
        "status": 404, "count": 1,
    }]
    assert contract.get("divergences", []) == []  # informational: not a divergence
    assert contract["network_connections_unserved"] == 0  # and no connection was made


def test_a_replay_with_no_registry_fetch_reports_no_side_request(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, captured, _ = _capture(env, monkeypatch, [{"prompt": "hi"}])
    result, replay, _, replayed = _replay(env, monkeypatch, capsule)  # warm cache: no fetch
    _assert_faithful(env, result, replay, captured, replayed, model_calls=1)
    assert "side_requests_unserved" not in replay["replay_contract"]
