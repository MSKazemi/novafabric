"""`nova eval card verify` never writes a signing key.

Bug: verify called ``ensure_keypair(identity)``, whose default ``create=True``
generates and saves a private key when none exists. ``verify --identity <typo>``
(or a verifier machine with an empty keyring) wrote a new private key into the
keyring, then reported a key_id mismatch; a later ``card sign --identity <typo>``
used that key without a word.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture
def keyring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nfhome"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    ring = tmp_path / "keyring"
    monkeypatch.setenv("NOVAFABRIC_KEYRING_DIR", str(ring))
    return ring


def _register_signed_card(tmp_path: Path) -> str:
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
    return "exact-match@0.1.0"


def _keys(ring: Path) -> set[str]:
    return {p.name for p in ring.glob("*.pem")} if ring.is_dir() else set()


def test_verify_with_an_unknown_identity_exits_2_and_writes_no_key(
    keyring: Path, tmp_path: Path
) -> None:
    ref = _register_signed_card(tmp_path)
    before = _keys(keyring)
    assert before, "signing is expected to have created the signer's key"

    result = runner.invoke(app, ["eval", "card", "verify", ref, "--identity", "signr"])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "nothing was created" in result.output.replace("\n", " ")
    assert _keys(keyring) == before


def test_verify_on_an_empty_keyring_writes_nothing(keyring: Path, tmp_path: Path) -> None:
    ref = _register_signed_card(tmp_path)
    for key in keyring.glob("*.pem"):
        key.unlink()

    result = runner.invoke(app, ["eval", "card", "verify", ref, "--identity", "signer"])

    assert result.exit_code == 2, result.output
    assert _keys(keyring) == set()


def test_verify_with_the_signers_key_still_passes(keyring: Path, tmp_path: Path) -> None:
    ref = _register_signed_card(tmp_path)

    result = runner.invoke(app, ["eval", "card", "verify", ref, "--identity", "signer"])

    assert result.exit_code == 0, result.output
    assert "signature_ok=True" in result.output
