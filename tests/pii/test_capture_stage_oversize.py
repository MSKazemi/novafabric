"""A text file too large for --pii-subject to protect is withheld and recorded."""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from pathlib import Path

import jsonschema
import pytest
from _sealed_capsule import seal_home

import novafabric.trust.keyring as kr
from novafabric.capture import secrets
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.pii.capture_stage import SubjectEnvelopeStage
from novafabric.pii.dek.store import DEKStore
from novafabric.pii.envelope import decode_text
from novafabric.trust.novaseal.capsule_verify import (
    capsule_digest_binding,
    capsule_seal_verifies,
)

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


def test_oversize_text_file_is_withheld(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 64)
    capsule = _capsule(tmp_path)
    (capsule / "outputs" / "blob.bin").write_bytes(b"\0" * 100)
    with caplog.at_level(logging.WARNING):
        errors = _run(capsule)

    assert [(e["target_ref"], e["reason"], e["action_taken"]) for e in errors] == [
        ("outputs/stdout.txt", "oversize", "drop")
    ]
    jsonschema.validate(errors[0], json.loads(_SCHEMA.read_text()))
    assert (capsule / "outputs" / "stdout.txt").read_text() == (
        "[novafabric: outputs/stdout.txt withheld — too large for --pii-subject]\n"
    )
    assert (capsule / "outputs" / "blob.bin").read_bytes() == b"\0" * 100
    assert "withheld the content of outputs/stdout.txt" in caplog.text
    assert SUBJECT not in caplog.text


def test_sealed_capsule_binds_the_withheld_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(kr, "_KEYRING_DIR", tmp_path / "keyring")
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    seal_home(tmp_path / "nfhome", monkeypatch)
    monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 64 * 1024)
    stage = SubjectEnvelopeStage(
        SUBJECT, pepper=b"pepper", dek_store_factory=lambda: DEKStore(tmp_path / "dek.db")
    )
    code = f"print('{SUBJECT} ' * 10000)"

    result = CaptureOrchestrator(base_dir=tmp_path / "runs", masking_pipeline=stage).run(
        command=[sys.executable, "-c", code]
    )

    capsule = result.capsule_dir
    data = (capsule / "outputs" / "stdout.txt").read_bytes()
    assert b"withheld" in data and SUBJECT.encode() not in data
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    proof = json.loads((capsule / "redaction-proof.json").read_text())
    target = next(t for t in proof["targets"] if t["ref"] == "outputs/stdout.txt")
    assert target["hash_after_redaction"] == digest
    assert ("outputs/stdout.txt", "drop") in [
        (e["target_ref"], e["action_taken"]) for e in proof["masker_errors"]
    ]
    binding = capsule_digest_binding(capsule)
    assert binding is not None
    assert binding.manifest_ok and binding.digests_ok, binding
    assert capsule_seal_verifies(capsule)


def test_file_within_the_bound_has_no_oversize_entry(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    errors = _run(capsule)
    assert [e["reason"] for e in errors] == ["raised"]  # the missing DEK store: masked
    assert SUBJECT not in (capsule / "outputs" / "stdout.txt").read_text()


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_oversize_utf16_text_is_withheld(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, encoding: str
) -> None:
    monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 64)
    capsule = _capsule(tmp_path)
    target = capsule / "outputs" / "stdout.txt"
    target.write_bytes(f"hello {SUBJECT} {'x' * 100}\n".encode(encoding))

    errors = _run(capsule)

    assert [(e["target_ref"], e["reason"]) for e in errors] == [("outputs/stdout.txt", "oversize")]
    assert b"withheld" in target.read_bytes()


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_small_utf16_text_is_protected_in_its_encoding(tmp_path: Path, encoding: str) -> None:
    capsule = _capsule(tmp_path)
    target = capsule / "outputs" / "stdout.txt"
    original = f"hello {SUBJECT}\n".encode(encoding)
    target.write_bytes(original)

    _run(capsule)  # no DEK store, so the subject is masked

    rewritten = target.read_bytes()
    assert rewritten[:2] == original[:2]  # byte order mark and order are kept
    text = rewritten.decode(encoding)
    assert SUBJECT not in text and "[REDACTED:" in text


def test_small_integer_arrays_stay_binary() -> None:
    assert decode_text(b"".join(i.to_bytes(2, "little") for i in range(1, 32)) * 4) is None


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_utf16_text_with_a_stray_trailing_byte_is_still_protected(
    tmp_path: Path, encoding: str
) -> None:
    capsule = _capsule(tmp_path)
    target = capsule / "outputs" / "stdout.txt"
    target.write_bytes(f"hello {SUBJECT}\n".encode(encoding) + b"\n")

    _run(capsule)

    rewritten = target.read_bytes()
    assert rewritten.endswith(b"\n")  # the stray byte is kept
    text = rewritten[:-1].decode(encoding)
    assert SUBJECT not in text and "[REDACTED:" in text
