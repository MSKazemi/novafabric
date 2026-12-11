"""verify_tsa_cert_chain checks every link's signature and finds the signer by purpose.

Certificates are throwaway ones generated here. A token carries them in a CMS
certificate SET, whose order is not defined, so the signer is identified by its
id-kp-timeStamping EKU (or signing keyUsage), never by position; and a chain
whose issuer is missing or whose signature does not verify is never valid.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.hazmat.primitives.serialization.pkcs7 import (
    PKCS7Options,
    PKCS7SignatureBuilder,
)
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from novafabric.trust._rfc3161 import TimestampError
from novafabric.trust.novaseal.timestamp import request_timestamp
from novafabric.trust.novaseal.trust_chain import verify_tsa_cert_chain

_NOT_BEFORE = datetime(2020, 1, 1, tzinfo=timezone.utc)
_NOT_AFTER = datetime(2035, 1, 1, tzinfo=timezone.utc)


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _ca(
    cn: str,
    key: ec.EllipticCurvePrivateKey,
    *,
    issuer: x509.Name | None = None,
    issuer_key: ec.EllipticCurvePrivateKey | None = None,
) -> x509.Certificate:
    return (
        x509.CertificateBuilder()
        .subject_name(_name(cn))
        .issuer_name(issuer or _name(cn))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_NOT_BEFORE)
        .not_valid_after(_NOT_AFTER)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(issuer_key or key, hashes.SHA256())
    )


def _tsa_leaf(
    cn: str,
    key: ec.EllipticCurvePrivateKey,
    issuer: x509.Name,
    signing_key: ec.EllipticCurvePrivateKey,
    *,
    eku: bool = True,
) -> x509.Certificate:
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(cn))
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_NOT_BEFORE)
        .not_valid_after(_NOT_AFTER)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    )
    if eku:
        builder = builder.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.TIME_STAMPING]), critical=True
        )
    return builder.sign(signing_key, hashes.SHA256())


def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _tsr(
    signer: x509.Certificate,
    signer_key: ec.EllipticCurvePrivateKey,
    extra: list[x509.Certificate],
) -> bytes:
    builder = PKCS7SignatureBuilder().set_data(b"dsse-bytes")
    builder = builder.add_signer(signer, signer_key, hashes.SHA256())
    for cert in extra:
        builder = builder.add_certificate(cert)
    token = builder.sign(Encoding.DER, [PKCS7Options.Binary])
    body = b"\x30\x03\x02\x01\x00" + token  # PKIStatusInfo{granted} + token
    n = len(body)
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    length = bytes([n]) if n < 0x80 else bytes([0x80 | len(raw)]) + raw
    return b"\x30" + length + body


# --------------------------------------------------------------------------- good


def test_good_two_level_chain_is_valid() -> None:
    root_key, tsa_key = _key(), _key()
    root = _ca("root", root_key)
    leaf = _tsa_leaf("tsa", tsa_key, root.subject, root_key)
    result = verify_tsa_cert_chain(_tsr(leaf, tsa_key, [root]))
    assert result.valid is True, result.error
    assert result.depth == 2
    assert result.subject == "CN=tsa"
    assert result.chain_subjects == ["CN=tsa", "CN=root"]
    assert result.eku_present is True
    assert result.self_signed is False


@pytest.mark.parametrize("order", ["intermediate-first", "root-first"])
def test_reordered_three_level_chain_is_valid_either_way(order: str) -> None:
    root_key, int_key, tsa_key = _key(), _key(), _key()
    root = _ca("root", root_key)
    intermediate = _ca("intermediate", int_key, issuer=root.subject, issuer_key=root_key)
    leaf = _tsa_leaf("tsa", tsa_key, intermediate.subject, int_key)
    extra = [intermediate, root] if order == "intermediate-first" else [root, intermediate]
    result = verify_tsa_cert_chain(_tsr(leaf, tsa_key, extra))
    assert result.valid is True, result.error
    assert result.subject == "CN=tsa"  # found by EKU, not by position
    assert result.chain_subjects == ["CN=tsa", "CN=intermediate", "CN=root"]


def test_existing_self_signed_single_cert_token_stays_valid() -> None:
    key = _key()
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name("test-tsa"))
        .issuer_name(_name("test-tsa"))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_NOT_BEFORE)
        .not_valid_after(_NOT_AFTER)
        .sign(key, hashes.SHA256())
    )
    result = verify_tsa_cert_chain(_tsr(cert, key, []))
    assert result.valid is True, result.error
    assert result.self_signed is True
    assert result.depth == 1


# --------------------------------------------------------------------------- failures


def test_forged_leaf_signature_is_invalid() -> None:
    root_key, forger_key, tsa_key = _key(), _key(), _key()
    root = _ca("root", root_key)
    # Names the real root as issuer, but is signed by someone else's key.
    leaf = _tsa_leaf("tsa", tsa_key, root.subject, forger_key)
    result = verify_tsa_cert_chain(_tsr(leaf, tsa_key, [root]))
    assert result.valid is False
    assert result.error is not None and "does not verify" in result.error


def test_forged_root_self_signature_is_invalid() -> None:
    root_key, other_key, tsa_key = _key(), _key(), _key()
    # A "root" whose self-signature was made with a different key.
    root = (
        x509.CertificateBuilder()
        .subject_name(_name("root"))
        .issuer_name(_name("root"))
        .public_key(root_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_NOT_BEFORE)
        .not_valid_after(_NOT_AFTER)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(other_key, hashes.SHA256())
    )
    leaf = _tsa_leaf("tsa", tsa_key, root.subject, root_key)
    result = verify_tsa_cert_chain(_tsr(leaf, tsa_key, [root]))
    assert result.valid is False
    assert result.error is not None and "self-signature" in result.error


def test_missing_issuer_is_invalid_not_a_short_valid_chain() -> None:
    root_key, tsa_key = _key(), _key()
    root = _ca("root", root_key)
    leaf = _tsa_leaf("tsa", tsa_key, root.subject, root_key)
    result = verify_tsa_cert_chain(_tsr(leaf, tsa_key, []))  # root not embedded
    assert result.valid is False
    assert result.error is not None and "not embedded" in result.error


def test_missing_root_above_an_intermediate_is_invalid() -> None:
    root_key, int_key, tsa_key = _key(), _key(), _key()
    root = _ca("root", root_key)
    intermediate = _ca("intermediate", int_key, issuer=root.subject, issuer_key=root_key)
    leaf = _tsa_leaf("tsa", tsa_key, intermediate.subject, int_key)
    result = verify_tsa_cert_chain(_tsr(leaf, tsa_key, [intermediate]))
    assert result.valid is False
    assert result.error is not None and "'CN=root'" in result.error


def test_two_timestamping_certificates_are_ambiguous() -> None:
    root_key, tsa_key, other_key = _key(), _key(), _key()
    root = _ca("root", root_key)
    leaf = _tsa_leaf("tsa", tsa_key, root.subject, root_key)
    decoy = _tsa_leaf("decoy-tsa", other_key, root.subject, root_key)
    result = verify_tsa_cert_chain(_tsr(leaf, tsa_key, [root, decoy]))
    assert result.valid is False
    assert result.error is not None and "cannot identify" in result.error


def test_no_identifiable_signer_among_several_is_invalid() -> None:
    root_key, tsa_key = _key(), _key()
    root = _ca("root", root_key)
    leaf = _tsa_leaf("tsa", tsa_key, root.subject, root_key, eku=False)  # no EKU, no keyUsage
    result = verify_tsa_cert_chain(_tsr(leaf, tsa_key, [root]))
    assert result.valid is False
    assert result.error is not None and "cannot identify" in result.error


def test_depth_limit_still_named_for_the_request_time_gate() -> None:
    root_key, int_key, tsa_key = _key(), _key(), _key()
    root = _ca("root", root_key)
    intermediate = _ca("intermediate", int_key, issuer=root.subject, issuer_key=root_key)
    leaf = _tsa_leaf("tsa", tsa_key, intermediate.subject, int_key)
    result = verify_tsa_cert_chain(_tsr(leaf, tsa_key, [intermediate, root]), max_depth=2)
    assert result.valid is False
    # timestamp._check_cert_chain hard-fails on this exact wording.
    assert result.error is not None and "exceeds max_depth" in result.error
    assert result.signature_failure is False


def test_signature_failure_flag_is_set_only_for_bad_signatures() -> None:
    root_key, forger_key, tsa_key = _key(), _key(), _key()
    root = _ca("root", root_key)
    forged = _tsa_leaf("tsa", tsa_key, root.subject, forger_key)
    assert verify_tsa_cert_chain(_tsr(forged, tsa_key, [root])).signature_failure is True
    genuine = _tsa_leaf("tsa", tsa_key, root.subject, root_key)
    missing = verify_tsa_cert_chain(_tsr(genuine, tsa_key, []))
    assert missing.valid is False
    assert missing.signature_failure is False


# --------------------------------------------------------------------------- request_timestamp


def _request(tsr: bytes, tmp_path: Path) -> bytes:
    with patch("novafabric.trust.novaseal.timestamp.add_rfc3161_timestamp", return_value=tsr):
        return request_timestamp(
            b"dsse-bytes",
            "https://tsa.invalid/tsr",
            nonce_store_path=tmp_path / "nonces.db",
        )


def test_request_timestamp_rejects_a_tsr_with_a_forged_chain_link(tmp_path: Path) -> None:
    root_key, forger_key, tsa_key = _key(), _key(), _key()
    root = _ca("root", root_key)
    leaf = _tsa_leaf("tsa", tsa_key, root.subject, forger_key)
    with pytest.raises(TimestampError, match="does not verify"):
        _request(_tsr(leaf, tsa_key, [root]), tmp_path)


def test_request_timestamp_rejects_a_forged_root(tmp_path: Path) -> None:
    root_key, int_key, other_key, tsa_key = _key(), _key(), _key(), _key()
    root = _ca("root", root_key, issuer_key=other_key)  # self-signature by the wrong key
    intermediate = _ca("intermediate", int_key, issuer=root.subject, issuer_key=root_key)
    leaf = _tsa_leaf("tsa", tsa_key, intermediate.subject, int_key)
    with pytest.raises(TimestampError, match="self-signature"):
        _request(_tsr(leaf, tsa_key, [intermediate, root]), tmp_path)


def test_request_timestamp_accepts_a_verified_chain(tmp_path: Path) -> None:
    root_key, tsa_key = _key(), _key()
    root = _ca("root", root_key)
    leaf = _tsa_leaf("tsa", tsa_key, root.subject, root_key)
    tsr = _tsr(leaf, tsa_key, [root])
    assert _request(tsr, tmp_path) == tsr


def test_request_timestamp_keeps_a_tsr_with_only_the_signer_cert(tmp_path: Path) -> None:
    # Incomplete, not forged: a TSA may embed only its own certificate.
    root_key, tsa_key = _key(), _key()
    root = _ca("root", root_key)
    leaf = _tsa_leaf("tsa", tsa_key, root.subject, root_key)
    tsr = _tsr(leaf, tsa_key, [])
    assert _request(tsr, tmp_path) == tsr
