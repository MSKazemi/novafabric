"""A record line nobody can read is never reported as "nothing recorded" or as fully served.

``nova capture``, ``nova replay --dry-run`` and ``GET /api/runs/{run_id}/replayability`` say what a
strict mocked replay would do with a capsule. A replay leaves out a line it cannot parse, so
the three of them have to say that such a line exists.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.cli.capture import _replayability_line
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags
from novafabric.replay._replayability_summary import (
    RECORD_NOT_READABLE,
    assess_capsule,
    parse_replayability,
    render,
)

MANIFEST = {
    "run_id": "01KTESTAAAAAAAAAAAAAAAAAAA",
    "status": "success",
    "command": ["python", "agent.py"],
    "capture_mode": "cli-wrapper",
    "exit_code": 0,
}
MODEL = json.dumps({
    "model_call_id": "m-1", "gen_ai.system": "openai", "status": "success",
    "gen_ai.response.choices": [{"index": 0, "message": {"content": "hi"}}],
})
#: Cut short, nested deeper than the decoder goes, an integer too long to convert.
UNDECODABLE = ['{"tool_call_id": "t-1", "tool_na', "[" * 200_000, "9" * 5_000]
MODELS, TOOLS, HEALTH = "model-calls.jsonl", "tool-calls.jsonl", "capture-health.json"


def _capsule(root: Path, **files: str) -> Path:
    capsule = root / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(MANIFEST))
    for name in (MODELS, TOOLS):
        (capsule / name).write_text("")
    for name, text in files.items():
        (capsule / name).write_text(text)
    return capsule


def _served_now(capsule: Path) -> dict[str, Any]:
    pytest.importorskip("fastapi")
    from novafabric.serve.routers.replay_workspace import _current

    doc, error, over = _current(capsule)
    assert (error, over) == (None, None)
    assert doc is not None
    return doc


def _both(capsule: Path) -> dict[str, Any]:
    """The capture-time document, after checking that the server gives the same one."""
    doc = assess_capsule(capsule, MANIFEST).as_dict()
    assert _served_now(capsule) == doc
    assert parse_replayability(render(assess_capsule(capsule, MANIFEST)).encode()) == doc
    return doc


@pytest.mark.parametrize("line", UNDECODABLE, ids=["cut short", "too deep", "too long"])
@pytest.mark.parametrize("stream", [MODELS, TOOLS])
def test_a_stream_of_undecodable_lines_is_not_an_empty_recording(
    tmp_path: Path, stream: str, line: str
) -> None:
    doc = _both(_capsule(tmp_path, **{stream: line + "\n\n" + line + "\n"}))
    assert "nothing_recorded" not in doc
    assert doc["replayable"] == "partial"
    assert doc["strict_mocked"] == "start", "a replay leaves the lines out and starts"
    (reason,) = doc["reasons"]
    assert (reason["code"], reason["count"], reason["refuses_strict"]) == (
        RECORD_NOT_READABLE, 2, False,
    )
    assert reason["by_file"] == {stream: 2}
    printed, full = _replayability_line(doc)
    assert not full, "--require-replayable must not pass"
    assert f"2 lines of {stream} could not be read" in printed
    assert "nothing was recorded" not in printed
    assert "would serve every" not in printed


def test_a_json_line_that_is_not_an_object_is_no_tool_call(tmp_path: Path) -> None:
    doc = _both(_capsule(tmp_path, **{TOOLS: "[1]\n42\n"}))
    assert "nothing_recorded" not in doc
    assert doc["replayable"] == "partial"
    assert doc["reasons"][0]["by_file"] == {TOOLS: 2}


def test_one_bad_line_among_served_calls_is_not_full(tmp_path: Path) -> None:
    doc = _both(_capsule(tmp_path, **{MODELS: MODEL + "\n" + MODEL[:-9] + "\n"}))
    assert doc["model_calls"]["servable"] == 1
    assert doc["replayable"] == "partial"


@pytest.mark.parametrize("text", ["{broken", "[]", "\udcff"])
def test_an_unreadable_drop_report_does_not_count_as_no_drops(tmp_path: Path, text: str) -> None:
    capsule = _capsule(tmp_path)
    (capsule / HEALTH).write_bytes(text.encode("utf-8", "surrogateescape"))
    doc = _both(capsule)
    assert "nothing_recorded" not in doc
    assert doc["replayable"] == "partial"
    assert doc["reasons"][0]["by_file"] == {HEALTH: 1}
    assert "capture-health.json could not be read" in _replayability_line(doc)[0]


@pytest.mark.parametrize("count", ["x", -1, True, False, None, 1.5, [2]])
@pytest.mark.parametrize("stream", [MODELS, TOOLS])
@pytest.mark.parametrize("block", ["dropped_events", "uncertain_events"])
def test_a_drop_count_that_is_no_count_does_not_read_as_no_drops(
    tmp_path: Path, block: str, stream: str, count: object
) -> None:
    doc = _both(_capsule(tmp_path, **{HEALTH: json.dumps({block: {stream: count}})}))
    assert "nothing_recorded" not in doc
    assert doc["replayable"] == "partial"
    assert [(r["code"], r["by_file"]) for r in doc["reasons"]] == [
        (RECORD_NOT_READABLE, {HEALTH: 1})
    ]


@pytest.mark.parametrize("counts", [None, "x", [], 3])
def test_drop_counts_that_are_no_mapping_do_not_read_as_no_drops(
    tmp_path: Path, counts: object
) -> None:
    doc = _both(_capsule(tmp_path, **{HEALTH: json.dumps({"dropped_events": counts})}))
    assert doc["replayable"] == "partial"
    assert doc["reasons"][0]["by_file"] == {HEALTH: 1}


def test_a_readable_count_is_kept_beside_one_that_is_not(tmp_path: Path) -> None:
    health = json.dumps({"dropped_events": {MODELS: 3, TOOLS: "x"}})
    doc = _both(_capsule(tmp_path, **{HEALTH: health}))
    assert {r["code"]: r["count"] for r in doc["reasons"]} == {
        RECORD_NOT_READABLE: 1, "model_call_not_recorded": 3,
    }


@pytest.mark.parametrize("drops", [{MODELS: 0, TOOLS: 0}, {"network_events.jsonl": "x"}, {}])
def test_zero_and_other_streams_leave_the_verdict_alone(
    tmp_path: Path, drops: dict[str, object]
) -> None:
    doc = _both(_capsule(tmp_path, **{HEALTH: json.dumps({"dropped_events": drops})}))
    assert (doc["replayable"], doc["reasons"]) == ("full", [])


def test_the_server_counts_the_calls_capture_dropped(tmp_path: Path) -> None:
    health = json.dumps({"dropped_events": {MODELS: 3}, "uncertain_events": {MODELS: 1}})
    doc = _both(_capsule(tmp_path, **{HEALTH: health}))
    assert "nothing_recorded" not in doc
    assert doc["replayable"] == "partial"
    assert doc["reasons"][0]["code"] == "model_call_not_recorded"


def test_an_empty_or_clean_recording_reads_as_before(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, **{MODELS: "\n  \n", HEALTH: "{}"})
    doc = _both(capsule)
    assert (doc["nothing_recorded"], doc["replayable"], doc["reasons"]) == (True, "full", [])
    (capsule / MODELS).write_text(MODEL + "\n\n")
    doc = _both(capsule)
    assert "nothing_recorded" not in doc
    assert (doc["replayable"], doc["reasons"]) == ("full", [])


@pytest.mark.parametrize("mode", ["mocked", "forensic"])
def test_the_dry_run_says_which_lines_it_left_out(tmp_path: Path, mode: str) -> None:
    capsule = _capsule(tmp_path, **{MODELS: "{broken\n", TOOLS: UNDECODABLE[0] + "\n[1]\n"})
    base = tmp_path / "replays"
    result = ReplayEngine(capsule, ReplayFlags(mode=mode, dry_run=True), base_dir=base).run()
    report = (base / result.replay_id / "dry_run_report.txt").read_text(encoding="utf-8")
    assert "No tool calls in this capsule" not in report
    assert f"{TOOLS}: 2 lines could not be read" in report
    assert f"{MODELS}: 1 line could not be read" in report


def test_the_dry_run_of_an_empty_capsule_reads_as_before(tmp_path: Path) -> None:
    base = tmp_path / "replays"
    result = ReplayEngine(
        _capsule(tmp_path), ReplayFlags(mode="mocked", dry_run=True), base_dir=base
    ).run()
    report = (base / result.replay_id / "dry_run_report.txt").read_text(encoding="utf-8")
    assert "[dry-run] No tool calls in this capsule.\n" in report
    assert "could not be read" not in report
    assert os.listdir(base) == [result.replay_id]
