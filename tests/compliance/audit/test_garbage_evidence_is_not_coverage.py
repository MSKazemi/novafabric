"""A file with no record in it is not evidence: size alone scored a control covered."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.compliance.audit.engine import _EVIDENCE_CHECKERS

#: Evidence type, its stream, and one record that type counts.
STREAMS = [
    ("model_calls", "model-calls.jsonl", '{"model_call_id": "m1"}'),
    ("tool_permissions", "tool-permission-events.jsonl", '{"decision": "allow"}'),
    ("policy_events", "tool-permission-events.jsonl", '{"decision": "deny"}'),
    ("lineage", "lineage.jsonl", '{"edge_type": "consumed"}'),
    ("tool_calls", "tool-calls.jsonl", '{"tool": "search"}'),
]
GARBAGE = 'x\n\n[1]\nnull\n"text"\n{}\n{"torn\n' + "[" * 100_000 + "\n"


@pytest.mark.parametrize(("evidence", "name", "record"), STREAMS)
def test_garbage_only_is_not_evidence(
    tmp_path: Path, evidence: str, name: str, record: str
) -> None:
    (tmp_path / name).write_text(GARBAGE)

    assert _EVIDENCE_CHECKERS[evidence](tmp_path) is False


@pytest.mark.parametrize(("evidence", "name", "record"), STREAMS)
def test_one_record_among_garbage_is_evidence(
    tmp_path: Path, evidence: str, name: str, record: str
) -> None:
    (tmp_path / name).write_text(GARBAGE + record + "\n")

    assert _EVIDENCE_CHECKERS[evidence](tmp_path) is True
