"""A damaged or unusual capsule is reported as such, never as whole and never as a crash."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from novafabric.mcp.evidence_server import EvidenceServer
from novafabric.mcp.evidence_tools import HUGE_NUMBER, EvidenceScope, EvidenceToolError

from .conftest import write_capsule


def test_a_stream_cut_short_is_named_and_a_whole_one_is_not(tmp_path: Path) -> None:
    write_capsule(tmp_path, "whole")
    cut = write_capsule(tmp_path, "cut")
    with (cut / "model-calls.jsonl").open("a") as stream:
        stream.write('{"model_call_id": "half')
    scope = EvidenceScope.from_paths([tmp_path])
    for tool in (
        scope.get_capsule_summary,
        scope.get_capsule_lineage,
        scope.verify_capsule,
        scope.replay_support,
    ):
        assert tool("cut")["torn_streams"] == ["model-calls.jsonl"]
        assert "torn_streams" not in tool("whole")
    assert scope.diff_capsules("cut", "whole")["a"]["torn_streams"] == ["model-calls.jsonl"]


def test_a_number_too_long_to_print_does_not_fail_the_call(tmp_path: Path) -> None:
    capsule = write_capsule(tmp_path, "c")
    write_capsule(tmp_path, "plain", duration_ms=5)
    with (capsule / "capsule.yaml").open("a") as manifest:
        manifest.write("duration_ms: 0x" + "f" * 8000 + "\n")
    scope = EvidenceScope.from_paths([tmp_path])
    result = scope.get_capsule_summary("c")
    assert result["fields"]["duration_ms"] == HUGE_NUMBER
    json.dumps(result)
    assert "duration_ms" in scope.diff_capsules("c", "plain")["fields"]["different"]
    assert scope.get_capsule_summary("plain")["fields"]["duration_ms"] == 5


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs enforced file permissions"
)
def test_what_cannot_be_read_is_not_reported_as_absent(tmp_path: Path) -> None:
    write_capsule(tmp_path, "open")
    closed = write_capsule(tmp_path, "shut")
    scope = EvidenceScope.from_paths([tmp_path])
    assert scope.list_capsules()["skipped_unreadable"] == 0
    try:
        closed.chmod(0)
        listed = scope.list_capsules()
        assert (listed["count"], listed["skipped_unreadable"]) == (1, 1)
        tmp_path.chmod(0)
        with pytest.raises(EvidenceToolError) as caught:
            scope.list_capsules()
        assert caught.value.code == "scope_unreadable"
        assert str(tmp_path) not in caught.value.message
    finally:
        tmp_path.chmod(0o700)
        closed.chmod(0o700)


def test_replay_support_keeps_capture_flags_when_a_file_is_unusable(tmp_path: Path) -> None:
    marked = write_capsule(tmp_path, "marked", metadata={"capture_incomplete": "x"})
    whole = write_capsule(tmp_path, "whole")
    for capsule in (marked, whole):
        (capsule / "model-calls.jsonl").write_text("3\n")
    scope = EvidenceScope.from_paths([tmp_path])
    for name, incomplete in (("marked", True), ("whole", False)):
        result = scope.replay_support(name)
        assert result["capture_incomplete"] is incomplete
        assert result["modes"]["forensic"]["status"] == "blocked"


def test_replay_support_reads_a_model_call_id_that_is_not_text(tmp_path: Path) -> None:
    capsule = write_capsule(tmp_path, "c")
    (capsule / "model-calls.jsonl").write_text('{"model_call_id": 5}\n')
    server = EvidenceServer(EvidenceScope.from_paths([tmp_path]))
    server.handle_message({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}})
    reply = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "replay_support", "arguments": {"capsule": "c"}},
        }
    )
    assert reply is not None and reply["result"]["isError"] is False
    blockers = reply["result"]["structuredContent"]["modes"]["exact"]["blockers"]
    assert {"code": "model_call_without_seed"} in blockers
