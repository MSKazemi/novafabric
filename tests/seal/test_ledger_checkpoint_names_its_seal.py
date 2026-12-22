"""A ledger checkpoint written on a sealed capsule names the seal it was written beside.

``.ledger/`` is added after sealing, so the seal does not cover it. The checkpoint's
signed body carries the id of the capsule's own seal, and ledger verification fails
a checkpoint that names another one, so a ``.ledger/`` copied from a different
capsule (or from before a seal was replaced) is refused. A checkpoint written
without a seal, or before this binding existed, carries none and verifies as before.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.trust.ledger import verify_ledger
from novafabric.trust.ledger._anchor import anchor_capsule
from novafabric.trust.ledger._checkpoint import checkpoint_path
from novafabric.trust.ledger._seal_binding import carried_seal_ids
from novafabric.trust.ledger._verify import LedgerExit
from novafabric.trust.novaseal.capsule_verify import derive_capsule_id

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

BINDING = "io.novafabric.seal_capsule_id"


class _Signer:
    keyid = "test"

    def __init__(self) -> None:
        self._key = Ed25519PrivateKey.generate()
        self.public_pem = self._key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )

    def sign(self, data: bytes) -> bytes:
        return self._key.sign(data)


def _capture(tmp_path: Path, name: str) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / name)
    return orch.run(command=[sys.executable, "-c", f"print({name!r})"]).capsule_dir


def _checkpoint(capsule: Path) -> dict[str, object]:
    return json.loads(checkpoint_path(capsule).read_text())  # type: ignore[no-any-return]


def _seal_id(capsule: Path) -> str:
    return derive_capsule_id((capsule / ".seal" / "manifest.dsse").read_bytes())


@pytest.mark.usefixtures("sealing")
def test_a_checkpoint_on_a_sealed_capsule_names_its_seal(tmp_path: Path) -> None:
    capsule = _capture(tmp_path, "one")
    anchor_capsule(capsule, _Signer())

    assert _checkpoint(capsule)["extensions"] == {BINDING: _seal_id(capsule)}
    assert verify_ledger(capsule).ok


@pytest.mark.usefixtures("sealing")
def test_a_ledger_copied_from_another_sealed_capsule_is_refused(tmp_path: Path) -> None:
    mine, other = _capture(tmp_path, "mine"), _capture(tmp_path, "other")
    anchor_capsule(other, _Signer())
    assert _seal_id(mine) != _seal_id(other)
    shutil.copytree(other / ".ledger", mine / ".ledger")

    verdict = verify_ledger(mine)

    assert not verdict.ok and verdict.exit == LedgerExit.TAMPER
    assert any("seal" in reason for reason in verdict.reasons)


@pytest.mark.usefixtures("sealing")
def test_a_checkpoint_naming_a_seal_the_capsule_no_longer_has_is_refused(
    tmp_path: Path,
) -> None:
    capsule = _capture(tmp_path, "gone")
    anchor_capsule(capsule, _Signer())
    shutil.rmtree(capsule / ".seal")

    verdict = verify_ledger(capsule)

    assert not verdict.ok and verdict.exit == LedgerExit.TAMPER


@pytest.mark.usefixtures("sealing")
def test_an_edited_binding_is_refused(tmp_path: Path) -> None:
    capsule = _capture(tmp_path, "edit")
    anchor_capsule(capsule, _Signer())
    path = checkpoint_path(capsule)
    record = json.loads(path.read_text())
    record["extensions"][BINDING] = "0" * 64
    path.write_text(json.dumps(record))

    assert verify_ledger(capsule).exit == LedgerExit.TAMPER


@pytest.mark.usefixtures("sealing")
def test_a_checkpoint_from_before_the_binding_still_verifies(tmp_path: Path) -> None:
    capsule = _capture(tmp_path, "old")
    anchor_capsule(capsule, _Signer())
    path = checkpoint_path(capsule)
    record = json.loads(path.read_text())
    del record["extensions"]
    path.write_text(json.dumps(record))

    assert verify_ledger(capsule).ok


def test_an_unsealed_capsule_gets_no_binding(tmp_path: Path) -> None:
    capsule = _capture(tmp_path, "plain")
    assert not (capsule / ".seal").exists()
    anchor_capsule(capsule, _Signer())

    assert "extensions" not in _checkpoint(capsule)
    assert verify_ledger(capsule).ok


# -- flows that touch a capsule's seal after ``ledger anchor`` could have run ----------------


@pytest.mark.usefixtures("sealing")
def test_a_redact_unseal_keeps_the_old_seal_acceptable(tmp_path: Path) -> None:
    """``nova redact --force-unseal`` renames ``.seal/`` away and does not reseal."""
    from novafabric.capsule._unseal import unseal_capsule

    capsule = _capture(tmp_path, "redacted")
    anchor_capsule(capsule, _Signer())
    bound = _seal_id(capsule)

    unseal_capsule(capsule, reason="test", command="nova redact")

    assert not (capsule / ".seal").exists()
    assert bound in carried_seal_ids(capsule)
    assert verify_ledger(capsule).ok


@pytest.mark.usefixtures("sealing")
def test_a_forced_manifest_write_leaves_the_seal_envelope_as_it_was(tmp_path: Path) -> None:
    """``--force-unseal`` on consent, insurance and science rewrites capsule.yaml only."""
    from novafabric.capsule._manifest_write import write_capsule_manifest

    capsule = _capture(tmp_path, "forced")
    anchor_capsule(capsule, _Signer())
    envelope = (capsule / ".seal" / "manifest.dsse").read_bytes()

    write_capsule_manifest(capsule, "run_id: changed\n", force_unseal=True)

    assert (capsule / ".seal" / "manifest.dsse").read_bytes() == envelope
    assert verify_ledger(capsule).ok


def test_only_capture_writes_a_seal_envelope() -> None:
    """No command seals or re-signs a capsule after capture, so no seal id can change.

    ``seal sign`` has no local backend and keeps a sigstore bundle under the data
    directory; ``seal approve`` and ``preservation reseal`` keep records outside
    ``.seal/``. A command that replaces ``.seal/manifest.dsse`` must come with a
    decision about the ledger bindings written before it, so it fails this list.
    """
    import re

    root = Path(__file__).parents[2] / "src" / "novafabric"
    write = re.compile(r"replace_capsule_file|write_bytes|write_text|atomic_write|copy|rename|replace")
    writers = sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if any(
            "manifest.dsse" in line and "tsr" not in line and write.search(line)
            for line in path.read_text().splitlines()
        )
    )
    assert writers == ["capture/finalize.py"]
