"""A redaction-evidence file that cannot be read makes the HIPAA proof incomplete.

A redaction file that is present but unreadable or malformed used to be dropped
without a trace: the proof listed only the files that parsed, so it looked as
complete as one built from a capsule with no such file. It is now named in
``unreadable_files`` and the proof's ``evidence_status`` is ``incomplete``.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from novafabric.compliance.export.hipaa_safe_harbor import (
    EVIDENCE_INCOMPLETE,
    STATUS_REDACTED,
    HIPAASafeHarborExporter,
    HIPAASafeHarborProof,
)

_FIXED_DT = datetime(2026, 5, 27, 12, 0, 0, tzinfo=timezone.utc)
_EMAIL = json.dumps({"redacted_items": [{"pii_type": "EMAIL"}]})


def _capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "cap-hipaa"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: run-hipaa\n", encoding="utf-8")
    return cap


def _proof(cap: Path) -> HIPAASafeHarborProof:
    return HIPAASafeHarborExporter(assessment_datetime=_FIXED_DT).build_proof(cap)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"{ not json", "not valid JSON"),
        (b"[1, 2]", "not a JSON object"),
        (b'{"redacted_items": 5}', "'redacted_items' is not a list"),
        (b'{"entries": "EMAIL"}', "'entries' is not a list"),
        (b"\xff\xfe", "not a readable regular UTF-8 file"),
        (b"[" * 100_000 + b"]" * 100_000, "not valid JSON"),
        (b'{"n": ' + b"9" * 5000 + b"}", "not valid JSON"),
    ],
    ids=[
        "not-json",
        "not-object",
        "items-not-list",
        "entries-not-list",
        "not-utf8",
        "too-deep",
        "huge-integer",
    ],
)
def test_malformed_redaction_file_makes_the_proof_incomplete(
    tmp_path: Path, content: bytes, reason: str
) -> None:
    cap = _capsule(tmp_path)
    (cap / "redaction-manifest.json").write_bytes(content)

    proof = _proof(cap)

    assert proof.evidence_status == EVIDENCE_INCOMPLETE
    assert len(proof.unreadable_files) == 1
    assert proof.unreadable_files[0].startswith("redaction-manifest.json: ")
    assert reason in proof.unreadable_files[0]
    assert "redaction-manifest.json" not in proof.source_files


def test_a_readable_file_still_counts_beside_an_unreadable_one(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    (cap / "redaction_manifest.json").write_text(_EMAIL, encoding="utf-8")
    (cap / "redaction-proof.json").write_text("{ broken", encoding="utf-8")

    proof = _proof(cap)

    by_id = {a.identifier: a for a in proof.identifiers}
    assert by_id["email_addresses"].status == STATUS_REDACTED
    assert "redaction_manifest.json" in proof.source_files
    assert proof.evidence_status == EVIDENCE_INCOMPLETE
    assert [u.split(":")[0] for u in proof.unreadable_files] == ["redaction-proof.json"]


def test_a_linked_redaction_file_is_unreadable_and_not_followed(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text(_EMAIL, encoding="utf-8")
    (cap / "redaction_manifest.json").symlink_to(outside)

    proof = _proof(cap)

    assert proof.evidence_status == EVIDENCE_INCOMPLETE
    assert proof.unreadable_files[0].startswith("redaction_manifest.json: ")
    by_id = {a.identifier: a for a in proof.identifiers}
    assert by_id["email_addresses"].status != STATUS_REDACTED


def test_unreadable_reason_carries_no_absolute_path(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    (cap / "redaction-manifest.json").write_bytes(b"\xff\xfe")

    proof = _proof(cap)

    assert str(tmp_path) not in json.dumps(proof.model_dump(mode="json"))


def test_unreadable_legal_hold_copy_is_reported(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    hold = cap / "legal_hold" / cap.name
    hold.mkdir(parents=True)
    (hold / "redaction-manifest.json").write_text("{ broken", encoding="utf-8")

    proof = _proof(cap)

    assert proof.unreadable_files == [
        f"legal_hold/{cap.name}/redaction-manifest.json: not valid JSON"
    ]
    assert proof.evidence_status == EVIDENCE_INCOMPLETE


def test_no_redaction_files_is_incomplete_and_lists_nothing(tmp_path: Path) -> None:
    proof = _proof(_capsule(tmp_path))
    assert proof.evidence_status == EVIDENCE_INCOMPLETE
    assert proof.unreadable_files == []


def test_all_readable_detection_records_are_still_incomplete(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    (cap / "redaction_manifest.json").write_text(_EMAIL, encoding="utf-8")
    proof = _proof(cap)
    assert proof.evidence_status == EVIDENCE_INCOMPLETE
    assert proof.unreadable_files == []


def test_unreadable_files_are_covered_by_the_digest(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    good = _capsule(tmp_path / "a")
    bad = _capsule(tmp_path / "b")
    (bad / "redaction-proof.json").write_text("{ broken", encoding="utf-8")
    assert _proof(good).proof_digest != _proof(bad).proof_digest
