"""A signer certificate is reported only when it holds the key the signature verified under.

A DSSE entry may carry both a ``pubkey`` and a ``cert``. The signature check verifies
under the ``pubkey``; the identity helpers then described the ``cert`` — whatever
certificate the entry carried. An entry signed by a fresh key beside a genuine
sealer's certificate was reported as signed by that sealer (subject, local-identity
marker and fingerprint), and that fingerprint chose the sealer log to consult.

Now an entry's certificate is attributed only when its SubjectPublicKeyInfo DER equals
the key the signature verified under. A mismatched entry fails identity verification
("certificate not bound to signing key"): no subject or fingerprint is reported, the
seal does not verify, and a CA bundle that validates another entry cannot raise the
identity level. The raw signature check is unchanged.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from novafabric.trust.novaseal import KeyConfig, NovaSeal, verify_seal_dir
from novafabric.trust.novaseal.capsule_verify import capsule_seal_verdict, verify_capsule
from novafabric.trust.novaseal.identity_trust import (
    CERT_NOT_BOUND_REASON,
    IDENTITY_CA_ANCHORED,
    IDENTITY_LOCAL_CA_PINNED,
    IDENTITY_NONE,
    IDENTITY_SELF_ASSERTED,
    signer_certificate_info,
    unbound_certificate_entries,
    verifying_signer_fingerprints,
)

from ._x509_pki import Node, Pki, attacker_entry, ecdsa_entry, make_pki


@pytest.fixture()
def sealed(tmp_path: Path) -> tuple[Path, Pki, Path]:
    """A capsule sealed with a CA-issued leaf K: ``(capsule_dir, pki, ca_bundle)``."""
    pki = make_pki("bind")
    key_path, cert_path = tmp_path / "seal.key", tmp_path / "seal.crt"
    key_path.write_bytes(pki.leaf.key_pem)
    cert_path.write_bytes(pki.leaf.cert_pem)
    seal = NovaSeal(
        config=KeyConfig(profile="local", key_path=str(key_path), cert_path=str(cert_path)),
        tsa_url="",
        db_path=str(tmp_path / "merkle.db"),
    )
    bundle = seal.seal({"run_id": "bind-001", "status": "success"})
    seal.__dict__["_merkle"].close()
    seal_dir = tmp_path / "capsule" / ".seal"
    seal_dir.mkdir(parents=True)
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry), encoding="utf-8")
    ca_bundle = tmp_path / "ca.pem"
    ca_bundle.write_bytes(pki.root.cert_pem + pki.intermediate.cert_pem)
    return seal_dir.parent, pki, ca_bundle


def _payload(env: dict[str, object]) -> bytes:
    raw = str(env["payload"])
    return base64.b64decode(raw.replace("-", "+").replace("_", "/") + "=" * (-len(raw) % 4))


def _set_signatures(capsule: Path, make: object) -> bytes:
    """Replace the envelope's signatures with ``make(payload)``; return the new bytes."""
    dsse = capsule / ".seal" / "manifest.dsse"
    env = json.loads(dsse.read_bytes())
    env["signatures"] = make(_payload(env))  # type: ignore[operator]
    data = json.dumps(env).encode("utf-8")
    dsse.write_bytes(data)
    return data


def _with_pubkey(node: Node, payload: bytes) -> dict[str, str]:
    """A genuine entry that carries its own key as ``pubkey`` beside its ``cert``."""
    pem = node.cert.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    return {**ecdsa_entry(node, payload), "pubkey": base64.b64encode(pem).decode("ascii")}


def _fingerprint(node: Node) -> str:
    return hashlib.sha256(node.cert.public_bytes(Encoding.DER)).hexdigest()


# ---------------------------------------------------------------------------
# Positive paths (unchanged)
# ---------------------------------------------------------------------------


def test_genuine_seal_reports_its_certificate(sealed: tuple[Path, Pki, Path]) -> None:
    capsule, pki, _ = sealed
    result = verify_seal_dir(capsule / ".seal")
    assert result.valid, result.errors
    assert result.certificate_bound is True
    assert result.identity_trust == IDENTITY_SELF_ASSERTED
    assert result.signer_subject == pki.leaf.cert.subject.rfc4514_string()


def test_pubkey_matching_its_certificate_is_bound(sealed: tuple[Path, Pki, Path]) -> None:
    capsule, pki, _ = sealed
    dsse = _set_signatures(capsule, lambda p: [_with_pubkey(pki.leaf, p)])
    assert unbound_certificate_entries(dsse) == ()
    info = signer_certificate_info(dsse)
    assert info is not None
    assert info.subject == pki.leaf.cert.subject.rfc4514_string()
    assert verifying_signer_fingerprints(dsse) == (_fingerprint(pki.leaf),)
    result = verify_seal_dir(capsule / ".seal")
    assert result.valid, result.errors
    assert result.identity_trust == IDENTITY_SELF_ASSERTED
    assert result.signer_subject == pki.leaf.cert.subject.rfc4514_string()


def test_genuine_seal_with_ca_bundle_is_anchored(sealed: tuple[Path, Pki, Path]) -> None:
    capsule, _, ca_bundle = sealed
    report = verify_capsule(capsule, ca_bundle=ca_bundle)
    assert report.valid, report.all_errors()
    assert report.result.identity_trust in (IDENTITY_CA_ANCHORED, IDENTITY_LOCAL_CA_PINNED)
    assert report.seal_binds_capsule is True


# ---------------------------------------------------------------------------
# A fresh key beside K's real certificate
# ---------------------------------------------------------------------------


def test_fresh_key_with_real_certificate_fails_identity(
    sealed: tuple[Path, Pki, Path],
) -> None:
    capsule, pki, _ = sealed
    dsse = _set_signatures(capsule, lambda p: [attacker_entry(p, pki.leaf.cert)])

    assert unbound_certificate_entries(dsse) == (0,)
    assert signer_certificate_info(dsse) is None
    assert verifying_signer_fingerprints(dsse) == ()

    result = verify_seal_dir(capsule / ".seal")
    assert result.signature_ok is True  # the raw signature check is unchanged
    assert result.certificate_bound is False
    assert result.valid is False
    assert result.identity_trust == IDENTITY_NONE
    assert result.signer_subject is None
    assert result.local_seal_identity is False
    assert f"signatures[0]: {CERT_NOT_BOUND_REASON}" in result.errors
    assert CERT_NOT_BOUND_REASON == "certificate not bound to signing key"


def test_fresh_key_without_a_certificate_is_not_a_binding_failure(
    sealed: tuple[Path, Pki, Path],
) -> None:
    """A bare-key entry claims no certificate, so it has nothing to bind (edge case)."""
    capsule, _, _ = sealed
    dsse = _set_signatures(capsule, lambda p: [attacker_entry(p, None)])
    assert unbound_certificate_entries(dsse) == ()
    result = verify_seal_dir(capsule / ".seal")
    assert result.certificate_bound is True
    assert result.signer_subject is None


# ---------------------------------------------------------------------------
# An envelope with one such entry is never verified (A23)
# ---------------------------------------------------------------------------


def test_one_unbound_entry_beside_a_genuine_one_is_not_verified(
    sealed: tuple[Path, Pki, Path],
) -> None:
    capsule, pki, ca_bundle = sealed
    dsse = _set_signatures(
        capsule, lambda p: [ecdsa_entry(pki.leaf, p), attacker_entry(p, pki.leaf.cert)]
    )
    assert unbound_certificate_entries(dsse) == (1,)
    # The genuine entry's certificate is still K's; the unbound one adds nothing.
    assert verifying_signer_fingerprints(dsse) == (_fingerprint(pki.leaf),)

    result = verify_seal_dir(capsule / ".seal")
    assert result.valid is False
    assert result.identity_trust == IDENTITY_NONE
    assert result.signer_subject is None
    assert f"signatures[1]: {CERT_NOT_BOUND_REASON}" in result.errors

    # The genuine entry chains to the CA bundle, but that does not lift the verdict.
    report = verify_capsule(capsule, ca_bundle=ca_bundle)
    assert report.chain_check is not None and report.chain_check.ok is True
    assert report.result.identity_trust == IDENTITY_NONE
    assert report.valid is False
    assert report.seal_binds_capsule is False

    verdict = capsule_seal_verdict(capsule)
    assert verdict.coverage == "invalid"
    assert verdict.reason == "certificate_not_bound"


def test_unbound_entry_first_does_not_lend_its_certificate(
    sealed: tuple[Path, Pki, Path],
) -> None:
    other = make_pki("victim").leaf
    capsule, pki, _ = sealed
    dsse = _set_signatures(
        capsule, lambda p: [attacker_entry(p, other.cert), ecdsa_entry(pki.leaf, p)]
    )
    assert unbound_certificate_entries(dsse) == (0,)
    info = signer_certificate_info(dsse)
    assert info is not None
    assert info.subject == pki.leaf.cert.subject.rfc4514_string()  # never the victim's
    assert _fingerprint(other) not in verifying_signer_fingerprints(dsse)
    assert verify_seal_dir(capsule / ".seal").valid is False
