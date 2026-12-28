"""``nova policy sign`` refuses a key and certificate that cannot make a valid policy.

It reported success for a key that was not the certificate's and for an expired
certificate, leaving a stored policy that nothing would accept.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.promote.policy_store import PolicyStore

DAY = timedelta(days=1)


def _pair(
    folder: Path,
    name: str,
    *,
    starts: timedelta = -DAY,
    ends: timedelta = DAY,
) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + starts)
        .not_valid_after(now + ends)
        .sign(key, hashes.SHA256())
    )
    key_path, cert_path = folder / f"{name}.pem", folder / f"{name}_cert.pem"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


def _sign(db: Path, key: Path, cert: Path) -> tuple[int, str]:
    result = CliRunner().invoke(
        app,
        [
            "policy", "sign", "--key", str(key), "--cert", str(cert),
            "--proposer-subjects", "proposer", "--approver-subjects", "approver",
            "--db", str(db),
        ],
    )
    return result.exit_code, " ".join(result.output.split())


def test_a_matching_valid_pair_signs(tmp_path: Path) -> None:
    db = tmp_path / "merkle.db"
    code, output = _sign(db, *_pair(tmp_path, "admin"))
    assert code == 0, output
    store = PolicyStore(db)
    assert len(store.list_all()) == 1
    store.close()


def test_a_key_that_is_not_the_certificates_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "merkle.db"
    key, _ = _pair(tmp_path, "one")
    _, cert = _pair(tmp_path, "two")
    code, output = _sign(db, key, cert)
    assert code == 1
    assert "does not match" in output
    assert not db.exists()


@pytest.mark.parametrize(
    ("starts", "ends", "said"),
    [(-2 * DAY, -DAY, "expired"), (DAY, 2 * DAY, "not valid before")],
)
def test_a_certificate_outside_its_validity_is_refused(
    tmp_path: Path, starts: timedelta, ends: timedelta, said: str
) -> None:
    db = tmp_path / "merkle.db"
    code, output = _sign(db, *_pair(tmp_path, "admin", starts=starts, ends=ends))
    assert code == 1
    assert said in output
    assert not db.exists()
