# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""A sealed capsule carrying ``replayability.nothing_recorded`` verifies like any other.

``nothing_recorded`` is one more key in ``replayability.json``, written before the seal's
per-file digest map is built. These tests capture a real workload that recorded no call, let
``nova capture`` seal it with a throwaway local identity (the path ``test_manifest_substitution``
uses), and check ``nova verify``, ``nova verify --strict`` and ``nova diff`` on it, next to the
same workload sealed without the key. A control edits the key out of a sealed capsule and shows
the seal does cover it, so the passing checks are not vacuous.
"""

from __future__ import annotations

import datetime
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay import _replayability_summary as rs

runner = CliRunner()


def _identity(tmp: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    key_path = tmp / "seal.key"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "nothing-recorded-seal")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp / "seal.crt"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


@pytest.fixture(scope="module")
def sealed(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    """Two sealed captures of the same workload: with and without ``nothing_recorded``."""
    tmp = tmp_path_factory.mktemp("sealed")
    home = tmp / "home"
    home.mkdir()
    key_path, cert_path = _identity(tmp)
    config = tmp / "novaseal.yaml"
    config.write_text(
        f"profile: local\nkey_path: {key_path}\ncert_path: {cert_path}\n"
        f"tsa_url: \nmerkle_db: {tmp / 'merkle.db'}\n"
    )
    work = tmp / "work"
    work.mkdir()
    script = work / "agent.py"
    script.write_text("print('answer: 42')\n")

    def capture(name: str) -> Path:
        runs = tmp / name
        runs.mkdir()
        result = runner.invoke(
            app, ["capture", "--output-dir", str(runs), sys.executable, str(script)]
        )
        assert result.exit_code == 0, result.output
        (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
        assert (capsule / ".seal").is_dir(), "the capture did not seal the capsule"
        return capsule

    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("NOVAFABRIC_HOME", str(home))
        mp.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(home / "audit.jsonl"))
        for name in ("NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_DB_PATH"):
            mp.delenv(name, raising=False)
        mp.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))
        mp.chdir(work)
        with_key = capture("with-key")
        with pytest.MonkeyPatch.context() as inner:
            # The same capture as a release before the field existed wrote it.
            inner.setattr(rs, "_nothing_recorded", lambda *a, **k: False)
            without_key = capture("without-key")
        yield {
            "with-key": with_key,
            "without-key": without_key,
            "config": config,
            "cert": cert_path,
        }


def _verify(sealed: dict[str, Any], capsule: Path, *args: str) -> Any:
    return runner.invoke(
        app, ["verify", str(capsule), "--seal-config", str(sealed["config"]), *args]
    )


@pytest.mark.parametrize("which", ["with-key", "without-key"])
def test_the_fixture_is_what_it_claims_to_be(sealed: dict[str, Any], which: str) -> None:
    text = (sealed[which] / "replayability.json").read_text()
    assert ('"nothing_recorded": true' in text) is (which == "with-key")


@pytest.mark.parametrize("which", ["with-key", "without-key"])
def test_a_sealed_capsule_verifies_with_or_without_the_key(
    sealed: dict[str, Any], which: str
) -> None:
    result = _verify(sealed, sealed[which])
    assert result.exit_code == 0, result.output
    assert "Signature (DSSE ECDSA P-256): OK" in result.output
    assert "Evidence binding (per-file sha256): OK" in result.output
    assert "Manifest binding (capsule.yaml == signed payload): OK" in result.output


@pytest.mark.parametrize("which", ["with-key", "without-key"])
def test_verify_strict_passes_with_or_without_the_key_when_the_signer_is_anchored(
    sealed: dict[str, Any], which: str
) -> None:
    result = _verify(sealed, sealed[which], "--strict", "--ca-bundle", str(sealed["cert"]))
    assert result.exit_code == 0, result.output
    assert "Signer certificate chain (CA bundle): OK" in result.output


def test_verify_strict_reads_the_same_with_or_without_the_key(sealed: dict[str, Any]) -> None:
    """Without a CA bundle ``--strict`` rejects a self-asserted signer. That is the signer, not
    the key: both capsules get the same exit code and the same reason."""
    results = {w: _verify(sealed, sealed[w], "--strict") for w in ("with-key", "without-key")}
    assert results["with-key"].exit_code == results["without-key"].exit_code == 1

    def _stable(output: str) -> list[str]:
        return [line for line in output.splitlines() if "NovaSeal verification" not in line]

    assert _stable(results["with-key"].output) == _stable(results["without-key"].output)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("with-key", "without-key"),
        ("without-key", "with-key"),
        ("with-key", "with-key"),
    ],
)
def test_nova_diff_sees_no_difference_for_the_key(sealed: dict[str, Any], a: str, b: str) -> None:
    result = runner.invoke(app, ["diff", str(sealed[a]), str(sealed[b])])
    assert result.exit_code == 0, result.output
    assert "No differences found." in result.output


def test_control_the_seal_does_cover_the_key(sealed: dict[str, Any], tmp_path: Path) -> None:
    """Editing the key out of a sealed capsule is tampering: the evidence binding fails."""
    import shutil

    copy = tmp_path / "tampered"
    shutil.copytree(sealed["with-key"], copy)
    path = copy / "replayability.json"
    path.write_text(path.read_text().replace('  "nothing_recorded": true,\n', ""))
    assert "nothing_recorded" not in path.read_text()
    result = _verify(sealed, copy)
    assert result.exit_code == 1, result.output
    assert "Evidence binding" in result.output
