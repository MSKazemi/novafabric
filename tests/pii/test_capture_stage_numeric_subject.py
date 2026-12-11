"""--pii-subject: a subject id written as a JSON number in an event stream is protected.

The walker hands only strings to the detector, so ``{"customer_id": 4815162342}``
for ``--pii-subject 4815162342`` stayed in plaintext with no manifest entry and no
error: the stage reported nothing to protect without having looked at the value.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from novafabric.pii.capture_stage import MANIFEST_FILENAME, SubjectEnvelopeStage
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import TOKEN_RE

PEPPER = b"stage-pepper"
RUN = "run-numeric"
NUMERIC_SUBJECT = "4815162342"


def _stage(store_path: Path, subject: str = NUMERIC_SUBJECT) -> SubjectEnvelopeStage:
    return SubjectEnvelopeStage(
        subject, pepper=PEPPER, dek_store_factory=lambda: DEKStore(store_path)
    )


def _run_on_tool_calls(tmp_path: Path, records: list[dict[str, Any]], subject: str) -> Any:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "tool-calls.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records)
    )
    _, errors = _stage(tmp_path / "dek.db", subject).run(
        capsule, RUN, targets=[("tool-calls.jsonl", "tool-call-arguments")]
    )
    lines = (capsule / "tool-calls.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines], errors, capsule


def test_numeric_subject_in_event_stream_is_encrypted(tmp_path: Path) -> None:
    records, errors, capsule = _run_on_tool_calls(
        tmp_path,
        [{"tool_name": "lookup", "arguments": {"customer_id": 4815162342}}],
        NUMERIC_SUBJECT,
    )
    assert errors == []
    value = records[0]["arguments"]["customer_id"]
    assert isinstance(value, str) and TOKEN_RE.search(value)
    assert NUMERIC_SUBJECT not in (capsule / "tool-calls.jsonl").read_text()
    manifest = json.loads((capsule / MANIFEST_FILENAME).read_text())
    assert any(
        e["field_path"].endswith("arguments.customer_id") for e in manifest["entries"]
    )


def test_other_numbers_keep_their_type(tmp_path: Path) -> None:
    record = {
        "tool_name": "lookup",
        "count": 1500,
        "ts": 1702345678,  # a 10-digit number that is not the subject id
        "ratio": 0.5,
        "flag": True,
        "contains_subject": 948151623420,  # the id glued inside a larger number
    }
    records, errors, capsule = _run_on_tool_calls(tmp_path, [record], NUMERIC_SUBJECT)
    assert errors == []
    assert records == [record]
    assert not (capsule / MANIFEST_FILENAME).exists()


def test_numbers_in_a_non_numeric_subject_run_are_untouched(tmp_path: Path) -> None:
    record = {"tool_name": "lookup", "arguments": {"id": 4815162342}}
    records, _, _ = _run_on_tool_calls(tmp_path, [record], "patient-0042")
    assert records == [record]


def test_numeric_subject_as_float_text(tmp_path: Path) -> None:
    records, _, _ = _run_on_tool_calls(
        tmp_path, [{"tool_name": "t", "arguments": {"code": 31.4159}}], "31.4159"
    )
    value = records[0]["arguments"]["code"]
    assert isinstance(value, str) and TOKEN_RE.search(value)


def test_numeric_subject_in_capsule_yaml_metadata_is_not_retyped(tmp_path: Path) -> None:
    # NovaFabric's own typed metadata keeps its numbers; only event streams take the path.
    stage = _stage(tmp_path / "dek.db", "1500")
    out, _, errors = stage.mask_mapping(
        {"duration_ms": 1500, "note": "ok"}, "capsule.yaml", "capsule-yaml", RUN
    )
    assert errors == []
    assert out["duration_ms"] == 1500
