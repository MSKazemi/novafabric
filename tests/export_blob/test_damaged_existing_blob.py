"""A blob already at the destination is skipped only if its bytes match its address."""

from __future__ import annotations

from pathlib import Path

from novafabric.evidence.signing import LocalSigner
from novafabric.export_blob.destinations import LocalDirDestination
from novafabric.export_blob.service import (
    CapsuleSelection,
    ExportResult,
    VerifyStatus,
    export_batch,
    verify_export_manifest,
)


def _fixture(tmp_path: Path) -> tuple[CapsuleSelection, LocalDirDestination, LocalSigner, bytes]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    key_path = tmp_path / "key.pem"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    capsule = tmp_path / "root" / "run-a"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: run-a\n")
    (capsule / "redaction-proof.json").write_text("{}")
    selection = CapsuleSelection([capsule], query=None, query_resolved_at="2026-07-14T00:00:00Z")
    return selection, LocalDirDestination(tmp_path / "out"), LocalSigner(key_path), public_pem


def _status(dest: LocalDirDestination, public_pem: bytes) -> VerifyStatus:
    return verify_export_manifest(dest.root / "export-manifest.json", public_pem).status


def test_damaged_blob_is_rewritten_not_skipped(tmp_path: Path) -> None:
    selection, dest, signer, public_pem = _fixture(tmp_path)
    content_hash = export_batch(selection, dest, signer).manifest.members[0].content_hash
    good = dest.get_blob(content_hash)
    assert good is not None
    (dest.root / "objects" / content_hash.removeprefix("sha256:")).write_bytes(good[:100])

    result: ExportResult = export_batch(selection, dest, signer)

    assert (result.written, result.skipped) == (1, 0)
    assert dest.get_blob(content_hash) == good
    assert _status(dest, public_pem) is VerifyStatus.VALID


def test_intact_blob_is_still_skipped(tmp_path: Path) -> None:
    selection, dest, signer, public_pem = _fixture(tmp_path)
    export_batch(selection, dest, signer)

    result = export_batch(selection, dest, signer)

    assert (result.written, result.skipped) == (0, 1)
    assert _status(dest, public_pem) is VerifyStatus.VALID
