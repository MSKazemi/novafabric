"""``nova seal sign --backend sigstore`` signs nothing over a capsule whose seal is broken.

A Sigstore signature is a public log entry that cannot be taken back, so it is
refused before any signing or network step, as the export commands and the
signing route of ``nova serve`` refuse.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _sealed_capsule import seal_home, sealed_capsule
from typer.testing import CliRunner

from novafabric.cli.main import app

SIGN = "novafabric.trust.novaseal.sigstore_signer.SigstoreSigner.sign_artifact"
BUNDLE = {"mediaType": "application/vnd.dev.sigstore.bundle+json;version=0.3"}


@pytest.fixture
def signed(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """The artifacts the (faked) signer was asked to sign."""
    calls: list[bytes] = []

    def fake(self: object, data: bytes) -> dict[str, str]:
        calls.append(data)
        return BUNDLE

    monkeypatch.setattr(SIGN, fake)
    return calls


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    return sealed_capsule(tmp_path / "cap")


def _sign(manifest: Path, home: Path) -> object:
    return CliRunner().invoke(
        app,
        ["seal", "sign", str(manifest), "--backend", "sigstore", "--capsule-id", "c1",
         "--home", str(home)],
    )


def test_a_capsule_edited_after_sealing_is_refused_and_nothing_is_signed(
    capsule: Path, signed: list[bytes], tmp_path: Path
) -> None:
    (capsule / "outputs" / "stdout.txt").write_text("edited after sealing\n")
    bundles = tmp_path / "bundles"

    result = _sign(capsule / "capsule.yaml", bundles)

    said = "".join(result.output.split())  # type: ignore[attr-defined]
    assert result.exit_code == 2, result.output  # type: ignore[attr-defined]
    assert "nothingwassigned" in said and "seal" in said
    assert signed == [], "the signer was reached over a broken seal"
    assert not bundles.exists(), "a bundle was stored"


def test_a_capsule_whose_seal_verifies_is_signed(
    capsule: Path, signed: list[bytes], tmp_path: Path
) -> None:
    result = _sign(capsule / "capsule.yaml", tmp_path / "bundles")

    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert len(signed) == 1


def test_a_capsule_that_was_never_sealed_is_still_signed(
    tmp_path: Path, signed: list[bytes]
) -> None:
    manifest = tmp_path / "unsealed" / "manifest.json"
    manifest.parent.mkdir()
    manifest.write_text("{}")

    result = _sign(manifest, tmp_path / "bundles")

    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert len(signed) == 1


def test_a_long_inline_manifest_is_signed(signed: list[bytes], tmp_path: Path) -> None:
    text = '{"note": "' + "a" * 400 + '"}'

    result = CliRunner().invoke(
        app, ["seal", "sign", text, "--backend", "sigstore", "--home", str(tmp_path / "h")]
    )

    assert result.exit_code == 0, result.output
    assert signed == [text.encode()]


def test_a_capsule_id_that_is_a_path_is_refused_before_signing(
    signed: list[bytes], tmp_path: Path
) -> None:
    result = CliRunner().invoke(
        app,
        ["seal", "sign", "{}", "--backend", "sigstore", "--capsule-id", "a/b",
         "--home", str(tmp_path / "h")],
    )

    assert result.exit_code == 1, result.output
    assert "nothingwassigned" in "".join(result.output.split())
    assert signed == []
