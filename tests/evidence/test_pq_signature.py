"""ML-DSA-65 countersignature: it verifies when it should and never passes otherwise."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from novafabric.evidence import pq_signature
from novafabric.evidence.pq_signature import (
    PqSignatureError,
    PqSigner,
    PqUnavailableError,
    sidecar_path,
    sign_bundle,
    verify_bundle_pq,
)

mldsa = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.mldsa")


def _keypair(directory: Path, name: str) -> tuple[Path, Path]:
    key = mldsa.MLDSA65PrivateKey.generate()
    private = directory / f"{name}.pem"
    public = directory / f"{name}.pub.pem"
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    return private, public


def _signed(tmp_path: Path) -> tuple[Path, Path]:
    private, public = _keypair(tmp_path, "pq")
    bundle = tmp_path / "bundle.zip"
    bundle.write_bytes(b"bundle bytes")
    sign_bundle(bundle, PqSigner(private))
    return bundle, public


def test_signed_bundle_verifies(tmp_path: Path) -> None:
    bundle, public = _signed(tmp_path)
    assert verify_bundle_pq(bundle, public).ok


def test_changed_bundle_fails(tmp_path: Path) -> None:
    bundle, public = _signed(tmp_path)
    bundle.write_bytes(b"other bytes")
    assert not verify_bundle_pq(bundle, public).ok


def test_other_key_fails(tmp_path: Path) -> None:
    bundle, _ = _signed(tmp_path)
    assert not verify_bundle_pq(bundle, _keypair(tmp_path, "other")[1]).ok


@pytest.mark.parametrize("content", [None, b"", b"[]", b"{}", b"not json"])
def test_missing_or_malformed_sidecar_fails(tmp_path: Path, content: bytes | None) -> None:
    bundle, public = _signed(tmp_path)
    if content is None:
        sidecar_path(bundle).unlink()
    else:
        sidecar_path(bundle).write_bytes(content)
    assert not verify_bundle_pq(bundle, public).ok


def test_library_without_ml_dsa_never_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, public = _signed(tmp_path)

    def unavailable() -> None:
        raise PqUnavailableError()

    monkeypatch.setattr(pq_signature, "_mldsa", unavailable)
    result = verify_bundle_pq(bundle, public)
    assert not result.ok
    assert "does not support" in result.detail


def test_wrong_key_type_cannot_sign(tmp_path: Path) -> None:
    _, public = _keypair(tmp_path, "pq")
    with pytest.raises(PqSignatureError):
        PqSigner(public)
