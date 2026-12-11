"""`nova eval card verify --trusted-key` checks a card against one pinned key.

A key found in the local keyring is not a trust anchor: verifying against it shows
only that a key on this machine signed the card. ``--trusted-key PATH`` pins the
signer's public key; ``--require-signature`` refuses to run without a pin and never
falls back to the keyring. Without either flag, a good signature is reported as
``valid under local key <fingerprint>, not pinned``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.trust.keyring import ensure_keypair, fingerprint_of

runner = CliRunner()
REF = "exact-match@0.1.0"


@pytest.fixture
def keyring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nfhome"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    ring = tmp_path / "keyring"
    monkeypatch.setenv("NOVAFABRIC_KEYRING_DIR", str(ring))
    return ring


def _register_signed_card(tmp_path: Path) -> Ed25519PublicKey:
    """Create, sign (identity ``signer``) and register a code card; return the signer key."""
    card = tmp_path / "card.json"
    new = runner.invoke(
        app,
        ["eval", "card", "new", "--source", "code", "--card-id", "exact-match",
         "--name", "Exact Match", "--out", str(card)],
    )
    assert new.exit_code == 0, new.output
    signed = runner.invoke(app, ["eval", "card", "sign", str(card), "--identity", "signer"])
    assert signed.exit_code == 0, signed.output
    reg = runner.invoke(app, ["eval", "card", "register", str(card)])
    assert reg.exit_code == 0, reg.output
    private_key, _ = ensure_keypair("signer", create=False)
    return private_key.public_key()


def _pub_pem(key: Ed25519PublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def _keys(ring: Path) -> set[str]:
    return {p.name for p in ring.glob("*.pem")} if ring.is_dir() else set()


def _flat(output: str) -> str:
    return " ".join(output.split())


# ── success ──────────────────────────────────────────────────────────────────


def test_pinned_signer_key_verifies(keyring: Path, tmp_path: Path) -> None:
    signer = _register_signed_card(tmp_path)
    pub = _write(tmp_path / "signer.pub", _pub_pem(signer))

    result = runner.invoke(
        app, ["eval", "card", "verify", REF, "--trusted-key", str(pub), "--require-signature"]
    )

    assert result.exit_code == 0, result.output
    assert "signature_ok=True" in result.output
    assert f"valid under pinned key {fingerprint_of(signer)}" in _flat(result.output)
    assert "not pinned" not in result.output


def test_pinned_verify_does_not_read_the_keyring(keyring: Path, tmp_path: Path) -> None:
    signer = _register_signed_card(tmp_path)
    pub = _write(tmp_path / "signer.pub", _pub_pem(signer))
    for key in keyring.glob("*.pem"):
        key.unlink()

    result = runner.invoke(app, ["eval", "card", "verify", REF, "--trusted-key", str(pub)])

    assert result.exit_code == 0, result.output
    assert _keys(keyring) == set(), "verify must never write a key"


# ── failure ──────────────────────────────────────────────────────────────────


def test_a_different_pinned_key_fails_with_exit_1(keyring: Path, tmp_path: Path) -> None:
    _register_signed_card(tmp_path)
    other = Ed25519PrivateKey.generate().public_key()
    pub = _write(tmp_path / "other.pub", _pub_pem(other))

    result = runner.invoke(
        app, ["eval", "card", "verify", REF, "--trusted-key", str(pub), "--require-signature"]
    )

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "signature_ok=False" in result.output
    assert f"does not verify under pinned key {fingerprint_of(other)}" in _flat(result.output)


def test_require_signature_without_trusted_key_exits_2_and_never_uses_the_keyring(
    keyring: Path, tmp_path: Path
) -> None:
    _register_signed_card(tmp_path)
    before = _keys(keyring)
    assert before, "signing is expected to have created the signer's key"

    result = runner.invoke(
        app, ["eval", "card", "verify", REF, "--identity", "signer", "--require-signature"]
    )

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    out = _flat(result.output)
    assert "--require-signature needs --trusted-key" in out
    assert "Nothing was created" in out
    assert "signature_ok" not in out, "no verdict may be printed from a keyring key"
    assert _keys(keyring) == before


def test_require_signature_refuses_before_reading_the_registry(keyring: Path) -> None:
    # The card does not exist: a not-found (exit 1) would mean the registry was opened first.
    result = runner.invoke(app, ["eval", "card", "verify", "nope@9.9.9", "--require-signature"])

    assert result.exit_code == 2, result.output
    assert "--require-signature needs --trusted-key" in _flat(result.output)
    assert _keys(keyring) == set()


def test_trusted_key_and_identity_are_exclusive(keyring: Path, tmp_path: Path) -> None:
    signer = _register_signed_card(tmp_path)
    pub = _write(tmp_path / "signer.pub", _pub_pem(signer))

    result = runner.invoke(
        app,
        ["eval", "card", "verify", REF, "--trusted-key", str(pub), "--identity", "signer"],
    )

    assert result.exit_code == 2, result.output
    assert "exclusive" in _flat(result.output)


# ── edge: unusable key files exit 2, never fall back ─────────────────────────


def test_missing_trusted_key_file_exits_2(keyring: Path, tmp_path: Path) -> None:
    _register_signed_card(tmp_path)

    result = runner.invoke(
        app, ["eval", "card", "verify", REF, "--trusted-key", str(tmp_path / "absent.pub")]
    )

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "cannot use --trusted-key" in _flat(result.output)
    assert "signature_ok" not in result.output


def test_trusted_key_file_with_two_keys_exits_2(keyring: Path, tmp_path: Path) -> None:
    signer = _register_signed_card(tmp_path)
    other = Ed25519PrivateKey.generate().public_key()
    pub = _write(tmp_path / "two.pub", _pub_pem(signer) + _pub_pem(other))

    result = runner.invoke(app, ["eval", "card", "verify", REF, "--trusted-key", str(pub)])

    assert result.exit_code == 2, result.output
    assert "holds 2 public keys" in _flat(result.output)


def test_a_private_key_file_is_not_accepted_as_a_trusted_key(
    keyring: Path, tmp_path: Path
) -> None:
    _register_signed_card(tmp_path)
    private_pem = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    path = _write(tmp_path / "secret.pem", private_pem)

    result = runner.invoke(app, ["eval", "card", "verify", REF, "--trusted-key", str(path)])

    assert result.exit_code == 2, result.output
    assert "cannot use --trusted-key" in _flat(result.output)


def test_garbage_trusted_key_file_exits_2(keyring: Path, tmp_path: Path) -> None:
    _register_signed_card(tmp_path)
    path = _write(tmp_path / "junk.pub", b"not a key\n")

    result = runner.invoke(app, ["eval", "card", "verify", REF, "--trusted-key", str(path)])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception


# ── unchanged path: keyring verification says it is not pinned ───────────────


def test_keyring_verify_says_not_pinned(keyring: Path, tmp_path: Path) -> None:
    signer = _register_signed_card(tmp_path)

    result = runner.invoke(app, ["eval", "card", "verify", REF, "--identity", "signer"])

    assert result.exit_code == 0, result.output
    assert "signature_ok=True" in result.output
    assert f"valid under local key {fingerprint_of(signer)}, not pinned" in _flat(result.output)
    assert "valid under pinned key" not in _flat(result.output)
