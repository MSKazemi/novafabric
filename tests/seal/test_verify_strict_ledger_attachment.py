"""``nova verify --strict --ledger-pubkey``: ``.ledger/`` as a verified post-seal attachment.

The seal does not cover ``.ledger/``, so ``--strict`` fails on it. With the ledger
signer's public key it is listed as a verified attachment instead, but only when the
checkpoint names this capsule's seal, its signature verifies under that key and every
file under ``.ledger/`` is one the checkpoint names and still says what was anchored.
In every other case the report is the one ``--strict`` gives without the option.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.trust.ledger._anchor import anchor_capsule
from novafabric.trust.ledger._checkpoint import checkpoint_path

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

runner = CliRunner()
FIELD = "verified_post_seal_attachments"


class _Signer:
    keyid = "test"

    def __init__(self) -> None:
        self._key = Ed25519PrivateKey.generate()
        self.public_pem = self._key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )

    def sign(self, data: bytes) -> bytes:
        return self._key.sign(data)


def _capture(tmp_path: Path, name: str = "run") -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / name)
    return orch.run(command=[sys.executable, "-c", f"print({name!r})"]).capsule_dir


def _pub(tmp_path: Path, signer: _Signer, name: str = "ledger.pub.pem") -> Path:
    path = tmp_path / name
    path.write_bytes(signer.public_pem)
    return path


def _anchored(tmp_path: Path, name: str = "run") -> tuple[Path, Path]:
    """A sealed, anchored capsule and the ledger signer's public key file."""
    capsule = _capture(tmp_path, name)
    signer = _Signer()
    anchor_capsule(capsule, signer)
    return capsule, _pub(tmp_path, signer)


def _ledger_files(capsule: Path) -> list[str]:
    return sorted(
        p.relative_to(capsule).as_posix() for p in (capsule / ".ledger").iterdir()
    )


def _verify(capsule: Path, *args: str) -> tuple[int, str]:
    result = runner.invoke(app, ["verify", "--strict", *args, str(capsule)])
    return result.exit_code, result.output


def _report(capsule: Path, *args: str) -> tuple[int, dict[str, Any]]:
    code, out = _verify(capsule, "--json", *args)
    return code, json.loads(out)


def _assert_reported_as_without_the_key(capsule: Path, key: Path) -> None:
    """Same exit code, text and JSON as plain ``--strict``; the field is empty."""
    plain = _verify(capsule)
    assert _verify(capsule, "--ledger-pubkey", str(key)) == plain

    code, without = _report(capsule)
    keyed_code, keyed = _report(capsule, "--ledger-pubkey", str(key))
    assert FIELD not in without
    assert keyed.pop(FIELD) == []
    assert (keyed_code, keyed) == (code, without)


@pytest.mark.usefixtures("sealing")
def test_a_ledger_bound_to_this_seal_and_signed_by_the_key_is_an_attachment(
    tmp_path: Path,
) -> None:
    capsule, key = _anchored(tmp_path)
    ledger = _ledger_files(capsule)

    code, today = _report(capsule)
    assert code == 1
    assert today["not_covered_by_seal"] == ledger
    assert today["unanchored_claims"] == ["files-not-covered"]
    assert FIELD not in today

    code, keyed = _report(capsule, "--ledger-pubkey", str(key))
    assert code == 0
    assert keyed[FIELD] == ledger
    assert keyed["not_covered_by_seal"] == []
    assert keyed["unanchored_claims"] == []

    code, text = _verify(capsule, "--ledger-pubkey", str(key))
    assert code == 0
    assert "verified post-seal attachment" in text
    assert "not covered by the seal (" not in text


@pytest.mark.usefixtures("sealing")
def test_another_uncovered_file_is_still_listed_and_still_fails(tmp_path: Path) -> None:
    capsule, key = _anchored(tmp_path)
    (capsule / "added.txt").write_text("after sealing\n")

    code, keyed = _report(capsule, "--ledger-pubkey", str(key))

    assert code == 1
    assert keyed[FIELD] == _ledger_files(capsule)
    assert keyed["not_covered_by_seal"] == ["added.txt"]
    assert keyed["unanchored_claims"] == ["files-not-covered"]


@pytest.mark.usefixtures("sealing")
def test_a_ledger_copied_from_another_capsule_is_not_an_attachment(tmp_path: Path) -> None:
    other, key = _anchored(tmp_path, "other")
    mine = _capture(tmp_path, "mine")
    shutil.copytree(other / ".ledger", mine / ".ledger")

    _assert_reported_as_without_the_key(mine, key)


@pytest.mark.usefixtures("sealing")
def test_a_checkpoint_that_names_no_seal_is_not_an_attachment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.trust.ledger import _seal_binding

    capsule = _capture(tmp_path)
    signer = _Signer()
    with monkeypatch.context() as patched:
        patched.setattr(_seal_binding, "current_seal_id", lambda _dir: None)
        anchor_capsule(capsule, signer)

    _assert_reported_as_without_the_key(capsule, _pub(tmp_path, signer))


@pytest.mark.usefixtures("sealing")
def test_the_wrong_key_is_not_an_attachment(tmp_path: Path) -> None:
    capsule, _ = _anchored(tmp_path)

    _assert_reported_as_without_the_key(capsule, _pub(tmp_path, _Signer(), "other.pem"))


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("extra", [".ledger/notes.txt", ".ledger/sub/model-calls.chain.json"])
def test_a_file_the_checkpoint_does_not_name_is_not_an_attachment(
    tmp_path: Path, extra: str
) -> None:
    capsule, key = _anchored(tmp_path)
    path = capsule / extra
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[]\n")

    _assert_reported_as_without_the_key(capsule, key)


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("field", ["link_hash", "record_hash", "prev_hash", "note"])
def test_an_edited_chain_is_not_an_attachment(tmp_path: Path, field: str) -> None:
    capsule, key = _anchored(tmp_path)
    chain = next(
        p for p in sorted((capsule / ".ledger").glob("*.chain.json")) if json.loads(p.read_text())
    )
    links = json.loads(chain.read_text())
    links[0][field] = "0" * 64
    chain.write_text(json.dumps(links, indent=2) + "\n")

    _assert_reported_as_without_the_key(capsule, key)


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("damage", [b"", b"[]", b"not json", b"[" * 100_000])
def test_a_damaged_checkpoint_is_not_an_attachment(tmp_path: Path, damage: bytes) -> None:
    capsule, key = _anchored(tmp_path)
    checkpoint_path(capsule).write_bytes(damage)

    _assert_reported_as_without_the_key(capsule, key)


@pytest.mark.usefixtures("sealing")
def test_a_linked_ledger_file_is_not_an_attachment(tmp_path: Path) -> None:
    capsule, key = _anchored(tmp_path)
    path = checkpoint_path(capsule)
    outside = tmp_path / "outside.json"
    path.rename(outside)
    path.symlink_to(outside)

    _assert_reported_as_without_the_key(capsule, key)


@pytest.mark.usefixtures("sealing")
def test_a_capsule_that_does_not_verify_gets_no_attachment(tmp_path: Path) -> None:
    capsule, key = _anchored(tmp_path)
    manifest = capsule / "capsule.yaml"
    manifest.write_text(manifest.read_text() + "edited: true\n")

    _assert_reported_as_without_the_key(capsule, key)


@pytest.mark.usefixtures("sealing")
def test_the_key_needs_strict(tmp_path: Path) -> None:
    capsule, key = _anchored(tmp_path)

    result = runner.invoke(app, ["verify", "--ledger-pubkey", str(key), str(capsule)])

    assert result.exit_code == 2
    assert "--strict" in result.output


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("content", [None, b"not a key\n"])
def test_a_key_that_cannot_be_used_is_a_usage_error(
    tmp_path: Path, content: bytes | None
) -> None:
    capsule, _ = _anchored(tmp_path)
    key = tmp_path / "bad.pem"
    if content is not None:
        key.write_bytes(content)

    code, out = _verify(capsule, "--ledger-pubkey", str(key))

    assert code == 2
    assert "--ledger-pubkey" in out


def test_the_key_is_refused_for_anything_but_a_capsule_directory(tmp_path: Path) -> None:
    # --strict alone reads an export manifest, so the refusal here is the key's own.
    manifest = tmp_path / "export-manifest.json"
    manifest.write_text(json.dumps({"export_id": "x", "batch_digest": "y"}))
    key = _pub(tmp_path, _Signer())

    code, out = _verify(manifest, "--ledger-pubkey", str(key))

    assert code == 2
    assert "--ledger-pubkey" in out
