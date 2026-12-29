"""A tool call capture lost is never reported as "nothing recorded" or as fully served."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.capture import REQUIRE_REPLAYABLE_EXIT, _replayability_line
from novafabric.cli.main import app
from novafabric.replay._replayability_summary import assess_capsule

MANIFEST = {
    "run_id": "01KTESTAAAAAAAAAAAAAAAAAAA",
    "status": "success",
    "command": ["python", "agent.py"],
    "capture_mode": "cli-wrapper",
    "exit_code": 0,
}
MODELS, TOOLS, HEALTH = "model-calls.jsonl", "tool-calls.jsonl", "capture-health.json"
CODE = "tool_call_not_recorded"
TOOL_CALL = json.dumps({
    "tool_call_id": "t-1", "tool_name": "search", "transport": "mcp", "status": "success",
    "arguments": {}, "result": {"content": [{"type": "text", "text": "found"}]},
}) + "\n"


def _doc(root: Path, health: dict[str, Any], tools: str = "") -> dict[str, Any]:
    """The capture-time document, after checking that the server gives the same one."""
    pytest.importorskip("fastapi")
    from novafabric.serve.routers.replay_workspace import _current

    capsule = root / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(MANIFEST))
    (capsule / MODELS).write_text("")
    (capsule / TOOLS).write_text(tools)
    (capsule / HEALTH).write_text(json.dumps(health))
    doc = assess_capsule(capsule, MANIFEST).as_dict()
    assert _current(capsule) == (doc, None, None)
    return doc


def _codes(doc: dict[str, Any]) -> list[tuple[str, int]]:
    return [(r["code"], r["count"]) for r in doc["reasons"]]


def test_a_dropped_tool_call_alone_is_not_an_empty_recording(tmp_path: Path) -> None:
    doc = _doc(tmp_path, {"dropped_events": {TOOLS: 3}})
    assert "nothing_recorded" not in doc
    assert (doc["replayable"], doc["strict_mocked"]) == ("partial", "start")
    assert _codes(doc) == [(CODE, 3)]
    assert doc["reasons"][0]["refuses_strict"] is False
    line, full = _replayability_line(doc)
    assert not full, "--require-replayable must not pass"
    assert "not every call is served -- 3 tool calls not recorded" in line
    assert "--dry-run" not in line, "a dry run of the records cannot show them"


def test_a_dropped_tool_call_beside_a_recorded_one_is_partial(tmp_path: Path) -> None:
    doc = _doc(tmp_path, {"dropped_events": {TOOLS: 1}}, TOOL_CALL)
    assert (doc["tool_calls"]["recorded"], doc["tool_calls"]["servable"]) == (1, 1)
    assert doc["replayable"] == "partial"
    assert _codes(doc) == [(CODE, 1)]
    assert "1 tool call not recorded" in _replayability_line(doc)[0]


@pytest.mark.parametrize("tools", ["", TOOL_CALL], ids=["alone", "beside a recorded call"])
def test_a_count_of_zero_leaves_the_verdict_alone(tmp_path: Path, tools: str) -> None:
    health = {"dropped_events": {TOOLS: 0}, "uncertain_events": {TOOLS: 0}}
    doc = _doc(tmp_path, health, tools)
    assert (doc["replayable"], doc["reasons"]) == ("full", [])
    assert doc.get("nothing_recorded") is (None if tools else True)


def test_an_uncertain_drop_is_said_as_up_to(tmp_path: Path) -> None:
    doc = _doc(tmp_path, {"dropped_events": {TOOLS: 2}, "uncertain_events": {TOOLS: 1}})
    assert _codes(doc) == [(CODE, 2)]
    assert "up to 2 tool calls not recorded" in _replayability_line(doc)[0]


@pytest.mark.parametrize(("stream", "kind"), [(TOOLS, "tool"), (MODELS, "model")])
def test_an_uncertain_count_without_a_drop_count_still_counts(
    tmp_path: Path, stream: str, kind: str
) -> None:
    """Capture writes the uncertain calls as a part of the dropped ones; a report that
    holds only that part does not say that nothing was lost."""
    doc = _doc(tmp_path, {"dropped_events": {}, "uncertain_events": {stream: 2}})
    assert "nothing_recorded" not in doc
    assert doc["replayable"] == "partial"
    assert _codes(doc) == [(f"{kind}_call_not_recorded", 2)]
    assert f"up to 2 {kind} calls not recorded" in _replayability_line(doc)[0]


def test_dropped_model_and_tool_calls_are_two_reasons(tmp_path: Path) -> None:
    doc = _doc(tmp_path, {"dropped_events": {TOOLS: 1, MODELS: 2}, "uncertain_events": {MODELS: 1}})
    assert _codes(doc) == [("model_call_not_recorded", 2), (CODE, 1)]
    line = _replayability_line(doc)[0]
    assert "up to 2 model calls not recorded" in line
    assert "; 1 tool call not recorded" in line, "only the model count is uncertain"
    assert "--dry-run" not in line


def test_require_replayable_fails_a_run_that_lost_a_tool_call(tmp_path: Path) -> None:
    """The whole path: workload recorder, hand-off, capture-health.json, exit code."""
    agent = tmp_path / "agent.py"
    agent.write_text(
        "from novafabric.capture.event_recorder import get_process_recorder\n"
        f"get_process_recorder().note_drop({TOOLS!r})\n"
    )
    result = CliRunner().invoke(app, [
        "capture", "--no-daemon", "--require-replayable",
        "--output-dir", str(tmp_path / "out"), sys.executable, str(agent),
    ])
    assert result.exit_code == REQUIRE_REPLAYABLE_EXIT, result.output
    assert "1 tool call not recorded" in " ".join(result.output.split())
