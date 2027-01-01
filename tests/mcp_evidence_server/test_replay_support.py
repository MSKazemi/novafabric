"""``replay_support``: which replay modes have no known blocker, without running any."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture import schema_validation
from novafabric.mcp import evidence_tools
from novafabric.mcp.evidence_server import EvidenceServer
from novafabric.mcp.evidence_tools import EvidenceScope, EvidenceToolError

from .conftest import PROMPT, SECRET, snapshot, write_capsule


def _scope(*roots: Path) -> EvidenceScope:
    return EvidenceScope.from_paths(list(roots))


def _capsule(runs: Path, **manifest: Any) -> Path:
    """A capsule with no recorded call, so only *manifest* decides what blocks."""
    capsule = write_capsule(runs, "r1", **manifest)
    (capsule / "model-calls.jsonl").write_text("")
    return capsule


def _codes(result: dict[str, Any], mode: str) -> list[str]:
    return [b["code"] for b in result["modes"][mode]["blockers"]]


def test_a_recorded_command_has_no_known_blocker_and_nothing_runs(runs: Path) -> None:
    marker = runs.parent / "ran"
    _capsule(runs, command=["touch", str(marker)])
    before = snapshot(runs)
    result = _scope(runs).replay_support("r1")
    assert result["executed"] is False
    assert result["seal"] == {"state": "unsealed"}
    for mode in ("forensic", "semantic", "mocked", "intervention"):
        assert result["modes"][mode]["status"] == "no_known_blocker", result["modes"][mode]
    assert _codes(result, "exact") == ["env_lock_not_deterministic"]
    assert snapshot(runs) == before
    assert not marker.exists()
    text = json.dumps(result)
    assert PROMPT not in text and SECRET not in text and str(marker) not in text


def test_a_call_the_health_report_counts_as_lost_blocks_exact(runs: Path) -> None:
    capsule = _capsule(runs)
    (capsule / "capture-health.json").write_text('{"dropped_events": {"model-calls.jsonl": 1}}')
    result = _scope(runs).replay_support("r1")
    assert "calls_not_captured" in _codes(result, "exact")
    assert result["modes"]["forensic"]["status"] == "no_known_blocker"


def test_an_imported_capsule_cannot_be_re_run(runs: Path) -> None:
    _capsule(runs, capture_mode="otel-import", command=[])
    result = _scope(runs).replay_support("r1")
    assert result["modes"]["mocked"]["status"] == "blocked"
    assert _codes(result, "mocked") == ["no_reexecutable_command"]
    assert "no_reexecutable_command" in _codes(result, "exact")
    assert result["modes"]["intervention"]["reexecutes_workload"] is False
    assert result["modes"]["forensic"]["status"] == "no_known_blocker"


def test_an_unservable_model_call_blocks_mocked_only(runs: Path) -> None:
    write_capsule(runs, "r1")  # its one model call records no response
    result = _scope(runs).replay_support("r1")
    assert result["modes"]["mocked"]["blockers"] == [
        {"code": "model_call_not_servable", "count": 1, "lifted_by": "--permissive"}
    ]
    assert result["modes"]["intervention"]["status"] == "no_known_blocker"
    assert "model_call_without_seed" in _codes(result, "exact")


def test_a_linked_call_stream_blocks_every_mode(runs: Path, tmp_path: Path) -> None:
    capsule = write_capsule(runs, "r1")
    outside = tmp_path / "outside.jsonl"
    outside.write_text("{}\n")
    (capsule / "tool-calls.jsonl").symlink_to(outside)
    result = _scope(runs).replay_support("r1")
    assert {m["status"] for m in result["modes"].values()} == {"blocked"}
    assert result["modes"]["forensic"]["blockers"] == [
        {"code": "required_file_unusable", "file": "tool-calls.jsonl"}
    ]


def test_an_over_limit_stream_is_unknown_not_guessed(
    runs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_capsule(runs, "r1")
    monkeypatch.setattr(evidence_tools, "MAX_REPLAY_RECORDS", 0)
    result = _scope(runs).replay_support("r1")
    assert {m["status"] for m in result["modes"].values()} == {"unknown"}
    assert _codes(result, "mocked") == ["input_too_large"]


@pytest.mark.parametrize("name", ["../r1", "/etc", "a/b", "", 7, None])
def test_only_a_capsule_name_is_accepted(runs: Path, name: Any) -> None:
    write_capsule(runs, "r1")
    with pytest.raises(EvidenceToolError) as caught:
        _scope(runs).replay_support(name)
    assert caught.value.code == "invalid_argument"


def test_the_server_offers_the_tool(runs: Path) -> None:
    write_capsule(runs, "r1")
    server = EvidenceServer(_scope(runs))
    server.handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    )
    response = server.handle_message({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "replay_support", "arguments": {"capsule": "r1"}},
    })
    assert response is not None
    assert response["result"]["isError"] is False
    assert response["result"]["structuredContent"]["executed"] is False


@pytest.mark.parametrize("declares", [True, False], ids=["declared-schema", "no-schema"])
def test_a_capsule_schema_is_never_evaluated_in_the_server(
    runs: Path, monkeypatch: pytest.MonkeyPatch, declares: bool
) -> None:
    """A capsule's own "pattern" can backtrack for hours holding the GIL, past any timeout."""
    capsule = _capsule(runs, command=["true"])
    (capsule / "env.lock").write_text("mode: deterministic\n")
    (capsule / "slow.json").write_text(
        json.dumps({"properties": {"q": {"type": "string", "pattern": "^(a+)+$"}}})
    )
    call = {
        "tool_call_id": "t1", "tool_name": "search", "status": "success",
        "arguments": {"q": "a" * 64 + "!"},
    }  # fmt: skip
    if declares:
        call["arguments_schema_ref"] = "slow.json"
    (capsule / "tool-calls.jsonl").write_text(json.dumps(call) + "\n")
    evaluated: list[str] = []

    def record(payload: object, ref: str, *args: object, **kwargs: object) -> bool:
        evaluated.append(ref)  # never run here: the real check would not return
        return True

    monkeypatch.setattr(schema_validation, "_check_target", record)
    exact = _scope(runs).replay_support("r1")["modes"]["exact"]

    assert evaluated == []
    assert exact["blockers"] == []
    assert ("schema_drift_not_checked" in exact["notes"]) is declares
    assert exact["status"] == ("unknown" if declares else "no_known_blocker")


def test_a_call_line_that_is_not_json_is_counted_not_silently_skipped(runs: Path) -> None:
    capsule = _capsule(runs, command=["true"])
    call = json.dumps({"tool_call_id": "t1", "tool_name": "search", "status": "success"})
    (capsule / "tool-calls.jsonl").write_text(call + "\n")
    whole = _scope(runs).replay_support("r1")
    assert "skipped_lines" not in whole
    assert all("call_lines_not_read" not in m["notes"] for m in whole["modes"].values())

    (capsule / "tool-calls.jsonl").write_text(f"{call}\n{{{SECRET}\n\n{call[:20]}\n")
    broken = _scope(runs).replay_support("r1")
    assert broken["skipped_lines"] == {"tool-calls.jsonl": 2}
    assert all("call_lines_not_read" in m["notes"] for m in broken["modes"].values())
    # `nova replay --mode exact` refuses such a capsule, so this answer does too.
    assert "call_lines_not_read" not in _codes(whole, "exact")
    assert "call_lines_not_read" in _codes(broken, "exact")
    assert broken["modes"]["exact"]["status"] == "blocked"
    assert "call_lines_not_read" not in _codes(broken, "forensic")
    assert SECRET not in json.dumps(broken)


_TOOL_ONLY = {"role": "assistant", "content": None, "tool_calls": [{"id": "t1"}]}
_TEXT = {"role": "assistant", "content": "done"}


@pytest.mark.parametrize(
    ("messages", "note"),
    [
        ([], "no_score_fewer_than_two_responses"),
        ([_TEXT], "no_score_fewer_than_two_responses"),
        ([_TOOL_ONLY, _TOOL_ONLY], "no_score_no_response_text"),
        ([_TOOL_ONLY, {"role": "assistant", "content": ""}], "no_score_no_response_text"),
        ([_TOOL_ONLY, _TEXT], None),  # one text is enough for a score (0.0 against empty)
        ([_TEXT, _TEXT], None),
    ],
)
def test_the_semantic_note_says_when_no_score_can_be_had(
    runs: Path, messages: list[dict[str, Any]], note: str | None
) -> None:
    capsule = _capsule(runs, command=["true"])
    (capsule / "model-calls.jsonl").write_text(
        "".join(
            json.dumps({"gen_ai.response.choices": [{"message": message}]}) + "\n"
            for message in messages
        )
    )
    notes = _scope(runs).replay_support("r1")["modes"]["semantic"]["notes"]
    assert [n for n in notes if n.startswith("no_score")] == ([note] if note else [])
