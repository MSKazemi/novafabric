"""``nova seal init`` with a local CA that has expired.

A leaf issued under an expired CA would end before it starts, so the
certificate builder raised ``ValueError`` and ``nova seal init`` crashed with a
traceback (the CLI only handles ``LocalIdentityError``). Rotation now refuses
cleanly before archiving anything; first setup archives the expired CA and
issues a new one, as it already did for an unusable half-CA.
"""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest
from cryptography import x509
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.trust.novaseal.local_identity import (
    ExpiredCaError,
    LocalIdentityError,
    LocalIdentityPaths,
    init_local_identity,
)

runner = CliRunner()
NOW = datetime.datetime.now(datetime.timezone.utc)
# CA_VALIDITY_DAYS is 3650: a CA made 11 years ago expired about a year ago.
LONG_AGO = NOW - datetime.timedelta(days=11 * 365)


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "nova-home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)
    return root


@pytest.fixture()
def expired(home: Path) -> LocalIdentityPaths:
    result = init_local_identity(home, now=LONG_AGO)
    assert result.status == "created"
    paths = LocalIdentityPaths(home)
    ca = x509.load_pem_x509_certificate(paths.ca_cert.read_bytes())
    assert ca.not_valid_after_utc < NOW  # precondition: the CA really expired
    return paths


def test_rotation_under_expired_ca_is_a_clean_error_and_changes_nothing(
    home: Path, expired: LocalIdentityPaths
) -> None:
    before = {p: p.read_bytes() for p in (expired.signing_key, expired.ca_key, expired.config)}
    with pytest.raises(ExpiredCaError, match="--new-ca"):
        init_local_identity(home, force=True)
    assert issubclass(ExpiredCaError, LocalIdentityError)
    assert not expired.archive_root.exists()
    assert {p: p.read_bytes() for p in before} == before


def test_cli_rotation_under_expired_ca_exits_1_without_traceback(
    home: Path, expired: LocalIdentityPaths
) -> None:
    result = runner.invoke(app, ["seal", "init", "--home", str(home), "--force"])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), result.exception
    assert "expired" in result.output


def test_rotation_with_new_ca_replaces_an_expired_ca(
    home: Path, expired: LocalIdentityPaths
) -> None:
    result = init_local_identity(home, force=True, new_ca=True)
    assert result.status == "rotated"
    ca = x509.load_pem_x509_certificate(expired.ca_cert.read_bytes())
    leaf = x509.load_pem_x509_certificate(expired.signing_cert.read_bytes())
    assert ca.not_valid_after_utc > NOW
    assert leaf.not_valid_before_utc < leaf.not_valid_after_utc
    assert leaf.not_valid_after_utc > NOW


def test_first_setup_archives_an_expired_ca_and_issues_a_new_one(
    home: Path, expired: LocalIdentityPaths
) -> None:
    old_ca = expired.ca_cert.read_bytes()
    expired.config.unlink()  # back to "nothing configured", CA left in place
    result = init_local_identity(home)
    assert result.status == "created"
    assert result.ca_reused is False
    assert result.archive_dir is not None
    assert (result.archive_dir / "ca.crt.pem").read_bytes() == old_ca
    assert (result.archive_dir / "ca.key.pem").exists()
    ca = x509.load_pem_x509_certificate(expired.ca_cert.read_bytes())
    assert ca.not_valid_after_utc > NOW
    assert result.leaf_not_after is not None and result.leaf_not_after > NOW


def test_a_current_ca_is_still_reused(home: Path) -> None:
    init_local_identity(home)
    paths = LocalIdentityPaths(home)
    ca_before = paths.ca_cert.read_bytes()
    result = init_local_identity(home, force=True)
    assert result.status == "rotated"
    assert result.ca_reused is True
    assert paths.ca_cert.read_bytes() == ca_before
