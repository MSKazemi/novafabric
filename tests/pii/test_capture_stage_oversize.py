"""A file the --pii-subject stage is too small to protect is recorded, not skipped silently."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import jsonschema
import pytest

from novafabric.capture import secrets
from novafabric.masking.xray import build_proof_xray
from novafabric.pii.capture_stage import SubjectEnvelopeStage
from novafabric.replay._fidelity import masker_touched

SUBJECT = "customer-4815"
_SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "masker-error.schema.json"


def _run(capsule: Path) -> list[dict[str, object]]:
    def _no_dek() -> object:
        raise OSError("no store")

    stage = SubjectEnvelopeStage(SUBJECT, pepper=b"pepper", dek_store_factory=_no_dek)  # type: ignore[arg-type]
    _findings, errors = stage.run(capsule, "01J0000000000000000000000A")
    return errors


def _capsule(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / "stdout.txt").write_text(f"hello {SUBJECT} " + "x" * 100 + "\n")
    return tmp_path


def test_oversize_file_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 64)
    capsule = _capsule(tmp_path)
    before = (capsule / "outputs" / "stdout.txt").read_bytes()
    with caplog.at_level(logging.WARNING):
        errors = _run(capsule)

    assert [(e["target_ref"], e["reason"], e["action_taken"]) for e in errors] == [
        ("outputs/stdout.txt", "oversize", "none")
    ]
    jsonschema.validate(errors[0], json.loads(_SCHEMA.read_text()))
    assert (capsule / "outputs" / "stdout.txt").read_bytes() == before
    assert "did NOT protect outputs/stdout.txt" in caplog.text
    assert SUBJECT not in caplog.text
    proof = {"masker_errors": errors}
    assert not masker_touched(proof, "outputs/stdout.txt")
    report = build_proof_xray(proof)
    assert report.masking_failures[0].action_taken == "none"


def test_file_within_the_bound_has_no_oversize_entry(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    errors = _run(capsule)
    assert [e["reason"] for e in errors] == ["raised"]  # the missing DEK store: masked
    assert SUBJECT not in (capsule / "outputs" / "stdout.txt").read_text()
