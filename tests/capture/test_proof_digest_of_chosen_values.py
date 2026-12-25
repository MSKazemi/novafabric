"""The proof's ``hash_before_redaction`` must not confirm a guess at a chosen value.

``match_hash`` of a value a person chose is keyed with a process key that is never
written, so that a reader of the capsule cannot test candidates. The digest of the
whole target keeps to the same rule.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import pytest

from novafabric import _fast_yaml
from novafabric.capture import secrets

# Built from two pieces, so that no scanner reads these as real credentials.
_CHOSEN = "tulip" + "42"
_URL = f"postgres://app:{_CHOSEN}@db.internal/x"
_TOKEN = "sk-ant-" + "Ab3" * 10
_FORM = re.compile(r"sha256:[0-9a-f]{64}")


def _plain(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _target(proof: dict[str, Any], ref: str) -> dict[str, Any]:
    (found,) = [t for t in proof["targets"] if t["ref"] == ref]
    return found


def _artifact(capsule: Path, content: bytes) -> Path:
    path = capsule / "outputs" / "conf.txt"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(content)
    return path


def _assert_no_guess_confirmed(target: dict[str, Any], original: bytes) -> None:
    assert _FORM.fullmatch(target["hash_before_redaction"])
    assert target["hash_before_redaction"] != _plain(original)


def test_an_artifact_with_a_chosen_value_leaves_no_digest_to_test_guesses(
    tmp_path: Path,
) -> None:
    original = f"db = {_URL}\n".encode()
    path = _artifact(tmp_path, original)

    proof = secrets.SecretScannerV0(tmp_path, "R1").scan_and_redact()

    target = _target(proof, "outputs/conf.txt")
    assert target["findings_count"] == 1
    _assert_no_guess_confirmed(target, original)
    # The digest of what is on disk stays checkable.
    assert target["hash_after_redaction"] == _plain(path.read_bytes())


def test_a_large_artifact_with_a_chosen_value_leaves_no_digest_to_test_guesses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 16)
    original = f"db = {_URL}\n".encode()
    path = _artifact(tmp_path, original)

    proof = secrets.SecretScannerV0(tmp_path, "R1").scan_and_redact()

    target = _target(proof, "outputs/conf.txt")
    assert target["findings_count"] == 1
    _assert_no_guess_confirmed(target, original)
    assert target["hash_after_redaction"] == _plain(path.read_bytes())


def test_a_dropped_binary_with_a_chosen_value_leaves_no_digest_to_test_guesses(
    tmp_path: Path,
) -> None:
    original = b"\x00\x01\x02" + _URL.encode() + b"\x00"
    path = _artifact(tmp_path, original)

    proof = secrets.SecretScannerV0(tmp_path, "R1").scan_and_redact()

    assert not path.exists()
    _assert_no_guess_confirmed(_target(proof, "outputs/conf.txt"), original)


def test_a_manifest_with_a_chosen_value_leaves_no_digest_to_test_guesses(
    tmp_path: Path,
) -> None:
    manifest = {"command": ["app"], "labels": {"db": _URL}}

    redacted, target, findings = secrets.SecretScannerV0(tmp_path, "R1").redact_manifest(
        manifest
    )

    assert findings
    _assert_no_guess_confirmed(target, _fast_yaml.dump(manifest).encode())
    assert target["hash_after_redaction"] == _plain(_fast_yaml.dump(redacted).encode())


def test_a_later_pass_that_finds_a_chosen_value_withdraws_the_earlier_digest(
    tmp_path: Path,
) -> None:
    scanner = secrets.SecretScannerV0(tmp_path, "R1")
    path = _artifact(tmp_path, b"nothing here\n")
    proof = scanner.scan_and_redact()
    first = _target(proof, "outputs/conf.txt")["hash_before_redaction"]
    path.write_bytes(f"db = {_URL}\n".encode())

    proof = scanner.residual_scan(proof)

    target = _target(proof, "outputs/conf.txt")
    assert target["findings_count"] == 1
    assert _FORM.fullmatch(target["hash_before_redaction"])
    assert target["hash_before_redaction"] != first
    assert target["hash_after_redaction"] == _plain(path.read_bytes())


@pytest.mark.parametrize("content", [f"key {_TOKEN}\n", "nothing here\n"])
def test_without_a_chosen_value_the_digest_is_the_plain_sha256(
    tmp_path: Path, content: str
) -> None:
    _artifact(tmp_path, content.encode())

    proof = secrets.SecretScannerV0(tmp_path, "R1").scan_and_redact()

    target = _target(proof, "outputs/conf.txt")
    assert target["hash_before_redaction"] == _plain(content.encode())
