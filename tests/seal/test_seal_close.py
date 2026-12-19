"""A ``NovaSeal`` can be closed, and capture closes the one it opens.

An open sqlite3 connection sits in a reference cycle, so one that is only dropped
stays open until the cycle collector runs and leaves ``merkle.db-wal`` behind. The
collector is off here: the files must be gone because the log was closed.
"""

from __future__ import annotations

import datetime
import gc
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from novafabric.adapters._capsule import begin_capture
from novafabric.trust.novaseal import KeyConfig, NovaSeal, SealError


@pytest.fixture(autouse=True)
def _no_cycle_collector() -> Iterator[None]:
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


@pytest.fixture
def signer(tmp_path: Path) -> KeyConfig:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "seal-close-test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    key_path, cert_path = tmp_path / "seal.key", tmp_path / "seal.crt"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return KeyConfig(profile="local", key_path=str(key_path), cert_path=str(cert_path))


def _log_files(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.glob("merkle.db*"))


def test_leaving_the_context_closes_the_log(tmp_path: Path, signer: KeyConfig) -> None:
    with NovaSeal(config=signer, tsa_url="", db_path=str(tmp_path / "merkle.db")) as seal:
        seal.seal({"run_id": "r1"})
        assert "merkle.db-wal" in _log_files(tmp_path)

    assert _log_files(tmp_path) == ["merkle.db"]


def test_close_may_be_repeated_and_a_closed_seal_refuses_to_seal(
    tmp_path: Path, signer: KeyConfig
) -> None:
    seal = NovaSeal(config=signer, tsa_url="", db_path=str(tmp_path / "merkle.db"))
    seal.close()
    seal.close()

    with pytest.raises(SealError):
        seal.seal({"run_id": "r1"})


@pytest.fixture
def configured(tmp_path: Path, signer: KeyConfig, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "novaseal.yaml"
    config.write_text(
        f"profile: local\nkey_path: {signer.key_path}\ncert_path: {signer.cert_path}\n"
        f"tsa_url: ''\nmerkle_db: {tmp_path / 'merkle.db'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))
    return tmp_path


def _capture(tmp_path: Path) -> Path:
    capture = begin_capture(framework="testfw", run_name="demo", data_dir=tmp_path / "runs")
    capture.finish()
    return capture.cap_dir


def test_an_in_process_capture_leaves_no_wal(configured: Path) -> None:
    capsule = _capture(configured)

    assert (capsule / ".seal" / "manifest.dsse").is_file()
    assert _log_files(configured) == ["merkle.db"]


def test_a_capture_whose_seal_fails_leaves_no_wal(
    configured: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: NovaSeal, *args: object, **kwargs: object) -> None:
        raise SealError("signing failed")

    monkeypatch.setattr(NovaSeal, "seal", refuse)

    capsule = _capture(configured)

    assert not (capsule / ".seal").exists()
    assert _log_files(configured) == ["merkle.db"]


def test_a_closed_seal_refuses_to_verify(configured: Path, signer: KeyConfig) -> None:
    capsule = _capture(configured)
    seal = NovaSeal(config=signer, tsa_url="", db_path=str(configured / "merkle.db"))
    assert seal.verify(capsule.name, str(capsule / ".seal")).signature_ok
    seal.close()

    with pytest.raises(SealError, match="closed"):
        seal.verify(capsule.name, str(capsule / ".seal"))
