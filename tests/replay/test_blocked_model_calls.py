"""A call ``--permissive`` lets through is blocked, not live, when no send can leave.

Only the Landlock backend is such a sandbox: no TCP even to loopback, no UDP, no
Unix sockets. Under bubblewrap a server inside the sandbox, or a Unix socket on a
visible path, can still answer, so its calls stay counted live.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.hooks._url_registry import load_url_registry
from novafabric.cli.main import app
from novafabric.replay._contract import ReplayEventLog, read_events, summarize
from novafabric.replay._dispatcher import MockModelDispatcher
from novafabric.replay._policy import SENDS_BLOCKED_ENV
from novafabric.replay._replay_capsule import PLACEHOLDER_EXT, replayed_streams
from novafabric.replay._unrecorded_model_call import UNRECORDED_MODEL_CALL

from .test_hermetic_replay import LANDLOCK, needs_landlock

runner = CliRunner()

# 192.0.2.0/24 is reserved for documentation: nothing answers there.
AGENT = """\
import os, httpx
if os.environ.get('SEND'):
    try:
        httpx.post('http://192.0.2.1:9/v1/messages', json={}, trust_env=False, timeout=5)
    except httpx.TransportError:
        pass
"""


@pytest.mark.parametrize("blocked", [True, False])
def test_a_call_let_through_is_counted_by_whether_it_can_leave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, blocked: bool
) -> None:
    if blocked:
        monkeypatch.setenv(SENDS_BLOCKED_ENV, "1")
    else:
        monkeypatch.delenv(SENDS_BLOCKED_ENV, raising=False)
    log = tmp_path / "events.jsonl"
    dispatcher = MockModelDispatcher([], divergence_policy="warn", events=ReplayEventLog(log))
    dispatcher._registry = load_url_registry()

    assert dispatcher._count_unrecorded_live("POST", "https://api.example.com/v1/chat/completions")

    events = read_events(log)
    report = summarize([], [], events, divergence_policy="warn", substitute_tools=True)
    assert report.model_calls_live == (0 if blocked else 1)
    assert report.as_dict().get("model_calls_blocked") == (1 if blocked else None)
    (message,) = [
        d["message"] for d in report.divergences if d["kind"] == UNRECORDED_MODEL_CALL
    ]
    assert ("blocked by --hermetic" in message) is blocked
    assert ("sent live" in message) is not blocked
    (record,) = replayed_streams([], [], events)[0]
    assert record["extensions"][PLACEHOLDER_EXT] == ("refused" if blocked else "live")


@needs_landlock
def test_a_landlock_replay_reports_a_let_through_call_as_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (work / "agent.py").write_text(AGENT)
    monkeypatch.chdir(work)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    captured = runner.invoke(app, ["capture", "--", sys.executable, "agent.py"])
    assert captured.exit_code == 0, captured.output
    capsule = next((tmp_path / "capsules").iterdir())

    monkeypatch.setenv("SEND", "1")  # the call the capsule holds no answer for
    replayed = runner.invoke(
        app,
        ["replay", *LANDLOCK, "--permissive", "--output-dir", str(tmp_path / "replays"),
         str(capsule)],
    )

    assert replayed.exit_code == 0, replayed.output
    result = next((tmp_path / "replays").glob("*/replay_result.yaml")).read_text()
    contract = yaml.safe_load(result)["replay_contract"]
    assert (contract["model_calls_live"], contract["model_calls_blocked"]) == (0, 1)
    said = " ".join(replayed.output.split())
    assert "blocked by --hermetic (--permissive): 1 model call" in said
    assert "sent live" not in said
    assert "observed, and blocked by --hermetic" in said
