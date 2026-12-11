"""A signing key NovaFabric cannot use is a clean error, never a traceback.

Every caller of ``LocalSigner`` reports ``OSError``/``ValueError`` and exits.
``cryptography`` raises ``TypeError`` for a passphrase-protected key loaded
without a password, and ``UnsupportedAlgorithm`` for a key type it cannot load;
both used to escape those handlers as a traceback.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.cli.evidence import evidence_app
from novafabric.evidence import signing
from novafabric.evidence.signing import LocalSigner, verify_with_pem

runner = CliRunner()


def _encrypted_key(tmp_path: Path) -> Path:
    pem = Ed25519PrivateKey.generate().private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(b"secret-passphrase"),
    )
    path = tmp_path / "encrypted.pem"
    path.write_bytes(pem)
    return path


def test_a_passphrase_protected_key_is_a_value_error(tmp_path: Path) -> None:
    key = _encrypted_key(tmp_path)
    with pytest.raises(ValueError, match="passphrase-protected"):
        LocalSigner(key)


def test_an_unloadable_key_type_is_a_value_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unsupported(data: bytes, password: object) -> object:
        raise UnsupportedAlgorithm("not supported by this backend")

    monkeypatch.setattr(signing.serialization, "load_pem_private_key", unsupported)
    path = tmp_path / "k.pem"
    path.write_bytes(b"-----BEGIN PRIVATE KEY-----\n-----END PRIVATE KEY-----\n")
    with pytest.raises(ValueError, match="not an ed25519 private key"):
        LocalSigner(path)


def test_an_unloadable_public_key_type_is_a_value_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unsupported(data: bytes) -> object:
        raise UnsupportedAlgorithm("not supported by this backend")

    monkeypatch.setattr(signing.serialization, "load_pem_public_key", unsupported)
    with pytest.raises(ValueError, match="not ed25519"):
        verify_with_pem(b"pem", b"pae", b"sig")


def test_an_unencrypted_key_still_loads(tmp_path: Path) -> None:
    priv, _pub = signing.generate_keypair(tmp_path / "keys")
    signer = LocalSigner(priv)
    assert signer.keyid.startswith("sha256:")


def test_cli_reports_a_passphrase_protected_key_cleanly(tmp_path: Path) -> None:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: run-key\n")
    key = _encrypted_key(tmp_path)

    result = runner.invoke(
        evidence_app,
        ["completeness", str(capsule), "--key", str(key), "-o", str(tmp_path / "out.json")],
    )

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "passphrase-protected" in result.output
    assert not (tmp_path / "out.json").exists()
