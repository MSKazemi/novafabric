"""A mocked replay that left out record lines it could not read says so, and is never faithful.

The replay runs on the records it can read. A line it cannot read may have been a recorded
call, so nothing shows that the replay made every recorded call again.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()
MODELS, TOOLS = "model-calls.jsonl", "tool-calls.jsonl"
CHECK = "recorded_calls_read"
CUT_SHORT = '{"tool_call_id": "t-1", "tool_na\n'
AGENT = "import os\nprint('hi' + os.environ.get('SKIPPED_EXTRA', ''))\n"


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var in ("FORCE_COLOR", "COLORTERM", "SKIPPED_EXTRA"):
        monkeypatch.delenv(var, raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT)
    result = runner.invoke(
        app, ["capture", "--output-dir", str(tmp_path / "runs"), sys.executable, str(agent)]
    )
    assert result.exit_code == 0, result.output
    (found,) = [p for p in (tmp_path / "runs").iterdir() if (p / "capsule.yaml").exists()]
    return found


def _add(capsule: Path, name: str, text: str) -> None:
    with (capsule / name).open("a", encoding="utf-8") as fh:
        fh.write(text)


def _replay(capsule: Path, *args: str) -> tuple[Any, dict[str, Any], str]:
    out = capsule.parent.parent / "replays"
    before = set(out.iterdir()) if out.exists() else set()
    result = runner.invoke(app, ["replay", str(capsule), "-o", str(out), *args])
    (replay_dir,) = set(out.iterdir()) - before
    replay = yaml.safe_load((replay_dir / "replay_result.yaml").read_text(encoding="utf-8"))
    return result, replay, " ".join(result.output.split())


def _checks(replay: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in replay["fidelity"]["checks"]}


def test_a_replay_that_read_every_line_reads_as_before(capsule: Path) -> None:
    _add(capsule, TOOLS, "\n  \n")  # a blank line is not a record
    result, replay, printed = _replay(capsule, "--require-faithful")
    assert result.exit_code == 0, result.output
    assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    assert CHECK not in _checks(replay)
    assert "could not be read" not in printed


@pytest.mark.parametrize(
    ("name", "text", "said"),
    [
        (TOOLS, CUT_SHORT, f"1 line of {TOOLS} could not be read"),
        (MODELS, CUT_SHORT * 2, f"2 lines of {MODELS} could not be read"),
        (TOOLS, "[1]\n", f"1 line of {TOOLS} could not be read"),
    ],
    ids=["tool line", "model lines", "not an object"],
)
def test_a_skipped_line_is_said_and_is_never_faithful(
    capsule: Path, name: str, text: str, said: str
) -> None:
    _add(capsule, name, text)
    result, replay, printed = _replay(capsule)
    assert result.exit_code == 0, "the replay itself still runs, as before"
    assert replay["status"] == "success"
    fidelity = replay["fidelity"]
    assert fidelity["verdict"] == "not_compared"
    check = _checks(replay)[CHECK]
    assert check["equal"] is None
    assert "advisory" not in check
    assert said in check["note"]
    assert fidelity["reason"] == check["note"]
    assert f"not compared: {CHECK}" in printed
    assert said in printed

    gate, _replay_doc, printed = _replay(capsule, "--require-faithful")
    assert gate.exit_code == 4, gate.output
    assert said in printed


def test_both_streams_are_named(capsule: Path) -> None:
    _add(capsule, MODELS, CUT_SHORT)
    _add(capsule, TOOLS, CUT_SHORT + "[1]\n")
    note = _checks(_replay(capsule)[1])[CHECK]["note"]
    assert f"1 line of {MODELS}, 2 lines of {TOOLS} could not be read" in note


def test_a_difference_still_decides_the_verdict_and_the_lines_are_said_too(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add(capsule, TOOLS, CUT_SHORT)
    monkeypatch.setenv("SKIPPED_EXTRA", " there")
    _result, replay, printed = _replay(capsule)
    assert replay["fidelity"]["verdict"] == "diverged"
    assert _checks(replay)[CHECK]["equal"] is None
    assert f"1 line of {TOOLS} could not be read" in printed


def test_a_json_model_line_that_is_not_an_object_still_refuses_the_replay(capsule: Path) -> None:
    """It counts as a model call replay cannot serve, as before: nothing runs."""
    _add(capsule, MODELS, "[1]\n")
    result, replay, _printed = _replay(capsule)
    assert (result.exit_code, replay["status"]) == (1, "aborted")
    assert replay["error"]["type"] == "ModelSurfaceNotServable"
