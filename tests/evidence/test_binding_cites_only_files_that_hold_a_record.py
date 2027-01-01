"""A binding cites a record file only when it holds what the audit would count."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.evidence.binding import build_bindings

_STREAMS = ("model-calls.jsonl", "lineage.jsonl", "tool-permission-events.jsonl")


def _capsule(tmp_path: Path, content: str) -> Path:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: r\n")
    for name in _STREAMS:
        (capsule / name).write_text(content)
    return capsule


@pytest.mark.parametrize("content", ["", "\n\n", "not json\n", "[1]\n"])
def test_a_file_with_no_record_is_not_evidence(tmp_path: Path, content: str) -> None:
    bindings = build_bindings(_capsule(tmp_path, content), "eu-ai-act-high-risk")

    assert {ref.path for b in bindings for ref in b.evidence_refs}.isdisjoint(_STREAMS)
    assert "satisfied" not in {b.binding_status for b in bindings}


def test_a_file_with_a_record_is_cited(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, '{"decision": "deny"}\n')

    bindings = build_bindings(capsule, "eu-ai-act-high-risk")

    assert {ref.path for b in bindings for ref in b.evidence_refs} >= set(_STREAMS)
