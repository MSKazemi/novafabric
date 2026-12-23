"""``replay_support``: which replay modes have no known blocker, without running any."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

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
