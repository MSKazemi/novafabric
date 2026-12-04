"""The signer chain is validated at a trusted timestamp's genTime (ADR-0327).

A local seal identity's leaf is valid for five years (``LEAF_VALIDITY_DAYS``). Checked
against "now", every capsule it sealed would stop verifying the day it expires, although
nothing about the capsule changed. With a timestamp token that verifies against the
verifier's own TSA anchors and covers ``manifest.dsse``, the envelope provably existed at
genTime, so the chain is validated then.

Acceptance criteria:

* Expired leaf + verified token whose genTime is inside the leaf's validity: chain passes,
  and the report says which instant it was validated at.
* Without TSA anchors (or with a token that fails its own check) the chain is validated
  now: the expired leaf fails exactly as before.
* A genTime after the leaf expired fails: the timestamp does not extend a certificate.
* A ``keyCompromise`` revocation published after genTime still fails the chain.
* CRL currency is judged now while revocation is evaluated as of genTime: a certificate
  on hold in today's CRL fails, and ``crl_strict`` with current CRLs passes.
* A genTime in the future is ignored (the chain is validated now).
* ``nova verify --json`` reports ``ca_chain_validated_at``.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path

import pytest
from cryptography import x509
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.trust.novaseal import KeyConfig, NovaSeal
from novafabric.trust.novaseal.capsule_verify import (
    AnchorCheck,
    signer_chain_check,
    trusted_signing_time,
    verify_capsule,
)

from ._tsa_pki import TokenSpec, TsaNode, make_tsa_cert, make_tsr
from ._x509_pki import NOW, Revoked, crl_der, make_cert, make_crl

DAY = datetime.timedelta(days=1)
#: When the capsule was sealed and stamped: inside the leaf's validity window.
SIGNED_AT = NOW - 200 * DAY
#: The leaf expired a month ago.
LEAF_EXPIRED = NOW - 30 * DAY


class Pki:
    def __init__(self) -> None:
        self.root = make_cert(
            "lt-root", issuer=None, ca=True, not_before=NOW - 900 * DAY, not_after=NOW + 900 * DAY
        )
        self.intermediate = make_cert(
            "lt-intermediate",
            issuer=self.root,
            ca=True,
            not_before=NOW - 800 * DAY,
            not_after=NOW + 800 * DAY,
        )
        self.leaf = make_cert(
            "lt-signer",
            issuer=self.intermediate,
            ca=False,
            not_before=NOW - 700 * DAY,
            not_after=LEAF_EXPIRED,
        )
        self.tsa_root = make_cert(
            "lt-tsa-root",
            issuer=None,
            ca=True,
            not_before=NOW - 900 * DAY,
            not_after=NOW + 900 * DAY,
        )
        self.tsa: TsaNode = make_tsa_cert(
            self.tsa_root, cn="lt-tsa", not_before=NOW - 800 * DAY, not_after=NOW + 800 * DAY
        )


@pytest.fixture(scope="module")
def pki() -> Pki:
    return Pki()


@pytest.fixture()
def sealed(tmp_path: Path, pki: Pki) -> tuple[Path, bytes]:
    """(capsule_dir, dsse_bytes) for a capsule sealed by the now-expired leaf."""
    key_path, cert_path = tmp_path / "seal.key", tmp_path / "seal.crt"
    key_path.write_bytes(pki.leaf.key_pem)
    cert_path.write_bytes(pki.leaf.cert_pem)
    seal = NovaSeal(
        config=KeyConfig(profile="local", key_path=str(key_path), cert_path=str(cert_path)),
        tsa_url="",
        db_path=str(tmp_path / "merkle.db"),
    )
    bundle = seal.seal({"run_id": "lt-001", "status": "success"})
    seal_dir = tmp_path / "capsule" / ".seal"
    seal_dir.mkdir(parents=True)
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry), encoding="utf-8")
    return seal_dir.parent, bundle.dsse_envelope


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _bundles(tmp_path: Path, pki: Pki) -> tuple[Path, Path]:
    ca = _write(tmp_path, "ca.pem", pki.intermediate.cert_pem + pki.root.cert_pem)
    tsa_ca = _write(tmp_path, "tsa-ca.pem", pki.tsa_root.cert_pem)
    return ca, tsa_ca


def _stamp(capsule_dir: Path, pki: Pki, dsse: bytes, gen_time: datetime.datetime) -> None:
    token = make_tsr(pki.tsa, TokenSpec(digest=hashlib.sha256(dsse).digest(), gen_time=gen_time))
    (capsule_dir / ".seal" / "manifest.dsse.tsr").write_bytes(token)


# ---------------------------------------------------------------------------
# trusted_signing_time: only a passed TSA check yields an instant
# ---------------------------------------------------------------------------


def test_no_tsa_check_or_a_failed_one_means_now() -> None:
    assert trusted_signing_time(None) is None
    failed = AnchorCheck(False, "bad token", gen_time=SIGNED_AT.isoformat())
    assert trusted_signing_time(failed) is None
    assert trusted_signing_time(AnchorCheck(True, "ok")) is None


def test_a_passed_tsa_check_yields_its_gen_time() -> None:
    passed = AnchorCheck(True, "ok", gen_time=SIGNED_AT.isoformat())
    assert trusted_signing_time(passed) == SIGNED_AT


def test_a_naive_gen_time_is_read_as_utc() -> None:
    naive = SIGNED_AT.replace(tzinfo=None).isoformat()
    assert trusted_signing_time(AnchorCheck(True, "ok", gen_time=naive)) == SIGNED_AT


# ---------------------------------------------------------------------------
# signer_chain_check with an explicit validation time
# ---------------------------------------------------------------------------


def test_expired_leaf_fails_now_and_passes_at_signing_time(
    tmp_path: Path, pki: Pki, sealed: tuple[Path, bytes]
) -> None:
    _, dsse = sealed
    ca, _ = _bundles(tmp_path, pki)
    now = signer_chain_check(dsse, ca)
    assert not now.ok and now.validated_at is None
    then = signer_chain_check(dsse, ca, validation_time=SIGNED_AT)
    assert then.ok, then.reason
    assert then.validated_at == SIGNED_AT.isoformat()
    assert "validated at the trusted timestamp" in then.reason


# ---------------------------------------------------------------------------
# verify_capsule end to end
# ---------------------------------------------------------------------------


def test_expired_signer_verifies_with_a_trusted_timestamp(
    tmp_path: Path, pki: Pki, sealed: tuple[Path, bytes]
) -> None:
    capsule_dir, dsse = sealed
    ca, tsa_ca = _bundles(tmp_path, pki)
    _stamp(capsule_dir, pki, dsse, SIGNED_AT)
    report = verify_capsule(capsule_dir, ca_bundle=ca, tsa_ca_bundle=tsa_ca)
    assert report.tsa_check is not None and report.tsa_check.ok, report.tsa_check
    assert report.chain_check is not None and report.chain_check.ok, report.chain_check.reason
    assert report.chain_check.validated_at == SIGNED_AT.isoformat()


def test_without_tsa_anchors_the_chain_is_validated_now(
    tmp_path: Path, pki: Pki, sealed: tuple[Path, bytes]
) -> None:
    capsule_dir, dsse = sealed
    ca, _ = _bundles(tmp_path, pki)
    _stamp(capsule_dir, pki, dsse, SIGNED_AT)  # present, but nothing to check it against
    report = verify_capsule(capsule_dir, ca_bundle=ca)
    assert report.tsa_check is None
    assert report.chain_check is not None and not report.chain_check.ok
    assert report.chain_check.validated_at is None


def test_a_token_from_an_untrusted_tsa_does_not_move_the_validation_time(
    tmp_path: Path, pki: Pki, sealed: tuple[Path, bytes]
) -> None:
    capsule_dir, dsse = sealed
    ca, _ = _bundles(tmp_path, pki)
    other_root = make_cert("other-tsa-root", issuer=None, ca=True, not_before=NOW - 900 * DAY)
    other_tsa = make_tsa_cert(other_root, cn="other-tsa", not_before=NOW - 800 * DAY)
    token = make_tsr(other_tsa, TokenSpec(digest=hashlib.sha256(dsse).digest(), gen_time=SIGNED_AT))
    (capsule_dir / ".seal" / "manifest.dsse.tsr").write_bytes(token)
    report = verify_capsule(
        capsule_dir, ca_bundle=ca, tsa_ca_bundle=_write(tmp_path, "t.pem", pki.tsa_root.cert_pem)
    )
    assert report.tsa_check is not None and not report.tsa_check.ok
    assert report.chain_check is not None and not report.chain_check.ok
    assert report.chain_check.validated_at is None


def test_a_token_for_another_envelope_does_not_move_the_validation_time(
    tmp_path: Path, pki: Pki, sealed: tuple[Path, bytes]
) -> None:
    capsule_dir, _ = sealed
    ca, tsa_ca = _bundles(tmp_path, pki)
    _stamp(capsule_dir, pki, b"some other envelope", SIGNED_AT)
    report = verify_capsule(capsule_dir, ca_bundle=ca, tsa_ca_bundle=tsa_ca)
    assert report.tsa_check is not None and not report.tsa_check.ok
    assert report.chain_check is not None and not report.chain_check.ok


def test_a_timestamp_after_expiry_does_not_extend_the_certificate(
    tmp_path: Path, pki: Pki, sealed: tuple[Path, bytes]
) -> None:
    capsule_dir, dsse = sealed
    ca, tsa_ca = _bundles(tmp_path, pki)
    _stamp(capsule_dir, pki, dsse, LEAF_EXPIRED + 5 * DAY)
    report = verify_capsule(capsule_dir, ca_bundle=ca, tsa_ca_bundle=tsa_ca)
    assert report.tsa_check is not None and report.tsa_check.ok
    assert report.chain_check is not None and not report.chain_check.ok
    assert "validated at the trusted timestamp" in report.chain_check.reason


def test_a_later_key_compromise_revocation_still_fails(
    tmp_path: Path, pki: Pki, sealed: tuple[Path, bytes]
) -> None:
    capsule_dir, dsse = sealed
    ca, tsa_ca = _bundles(tmp_path, pki)
    _stamp(capsule_dir, pki, dsse, SIGNED_AT)
    crl_dir = tmp_path / "crls"
    crl_dir.mkdir()
    revoked = Revoked(
        pki.leaf.cert.serial_number, SIGNED_AT + 10 * DAY, x509.ReasonFlags.key_compromise
    )
    (crl_dir / "intermediate.crl").write_bytes(crl_der(make_crl(pki.intermediate, (revoked,))))
    (crl_dir / "root.crl").write_bytes(crl_der(make_crl(pki.root)))
    report = verify_capsule(capsule_dir, ca_bundle=ca, tsa_ca_bundle=tsa_ca, crl_dir=crl_dir)
    assert report.chain_check is not None and not report.chain_check.ok
    assert "key_compromise" in report.chain_check.reason.lower() or "revoked" in (
        report.chain_check.reason.lower()
    ), report.chain_check.reason


def test_a_later_superseded_revocation_does_not_fail(
    tmp_path: Path, pki: Pki, sealed: tuple[Path, bytes]
) -> None:
    """Revocation for a non-compromise reason after genTime leaves earlier use valid."""
    capsule_dir, dsse = sealed
    ca, tsa_ca = _bundles(tmp_path, pki)
    _stamp(capsule_dir, pki, dsse, SIGNED_AT)
    crl_dir = tmp_path / "crls"
    crl_dir.mkdir()
    revoked = Revoked(
        pki.leaf.cert.serial_number, SIGNED_AT + 10 * DAY, x509.ReasonFlags.superseded
    )
    (crl_dir / "intermediate.crl").write_bytes(crl_der(make_crl(pki.intermediate, (revoked,))))
    (crl_dir / "root.crl").write_bytes(crl_der(make_crl(pki.root)))
    report = verify_capsule(capsule_dir, ca_bundle=ca, tsa_ca_bundle=tsa_ca, crl_dir=crl_dir)
    assert report.chain_check is not None and report.chain_check.ok, report.chain_check.reason


def test_cli_json_reports_the_validation_time(
    tmp_path: Path, pki: Pki, sealed: tuple[Path, bytes]
) -> None:
    capsule_dir, dsse = sealed
    ca, tsa_ca = _bundles(tmp_path, pki)
    _stamp(capsule_dir, pki, dsse, SIGNED_AT)
    config = tmp_path / "novaseal.yaml"
    config.write_text(
        f"profile: local\nkey_path: {tmp_path / 'seal.key'}\ncert_path: {tmp_path / 'seal.crt'}\n"
        f"tsa_url: \nmerkle_db: {tmp_path / 'm.db'}\n"
    )
    result = CliRunner().invoke(
        app,
        [
            "verify",
            str(capsule_dir),
            "--seal-config",
            str(config),
            "--ca-bundle",
            str(ca),
            "--tsa-ca-bundle",
            str(tsa_ca),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["ca_chain_ok"] is True
    assert doc["ca_chain_validated_at"] == SIGNED_AT.isoformat()


def _crls(tmp_path: Path, pki: Pki, *revoked: Revoked) -> Path:
    """Current CRLs for the signer PKI (issued today), with *revoked* on the intermediate's."""
    crl_dir = tmp_path / "crls"
    crl_dir.mkdir(exist_ok=True)
    (crl_dir / "intermediate.crl").write_bytes(crl_der(make_crl(pki.intermediate, revoked)))
    (crl_dir / "root.crl").write_bytes(crl_der(make_crl(pki.root)))
    (crl_dir / "tsa-root.crl").write_bytes(crl_der(make_crl(pki.tsa_root)))
    return crl_dir


def test_a_hold_in_the_current_crl_fails_at_the_trusted_timestamp(
    tmp_path: Path, pki: Pki, sealed: tuple[Path, bytes]
) -> None:
    """Attack review F1: CRL currency judged at genTime skipped today's certificateHold."""
    capsule_dir, dsse = sealed
    ca, tsa_ca = _bundles(tmp_path, pki)
    _stamp(capsule_dir, pki, dsse, SIGNED_AT)
    hold = Revoked(
        pki.leaf.cert.serial_number, SIGNED_AT - 50 * DAY, x509.ReasonFlags.certificate_hold
    )
    report = verify_capsule(
        capsule_dir, ca_bundle=ca, tsa_ca_bundle=tsa_ca, crl_dir=_crls(tmp_path, pki, hold)
    )
    assert report.chain_check is not None and not report.chain_check.ok, report.chain_check.reason


def test_strict_crls_that_are_current_now_pass_at_the_trusted_timestamp(
    tmp_path: Path, pki: Pki, sealed: tuple[Path, bytes]
) -> None:
    """Attack review F2: with currency judged at genTime every current CRL read stale."""
    capsule_dir, dsse = sealed
    ca, tsa_ca = _bundles(tmp_path, pki)
    _stamp(capsule_dir, pki, dsse, SIGNED_AT)
    report = verify_capsule(
        capsule_dir,
        ca_bundle=ca,
        tsa_ca_bundle=tsa_ca,
        crl_dir=_crls(tmp_path, pki),
        crl_strict=True,
    )
    assert report.chain_check is not None and report.chain_check.ok, report.chain_check.reason
    assert report.chain_check.validated_at == SIGNED_AT.isoformat()


def test_a_future_gen_time_is_ignored() -> None:
    """Attack review F4: a skewed TSA must not validate a not-yet-valid certificate."""
    future = datetime.datetime.now(datetime.UTC) + 20 * DAY
    assert trusted_signing_time(AnchorCheck(True, "ok", gen_time=future.isoformat())) is None
