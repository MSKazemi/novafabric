"""Signer-identity trust levels reported by ``nova verify`` (ADR-0301, experimental).

A level states what the **verifier** established about who signed, never what the
sealer claims:

* ``none`` — no signature verified; nothing is attested.
* ``self-asserted`` — the signature verifies under the key in the envelope's own
  certificate, and nothing the verifier trusts vouches for that certificate. It proves
  the *holder of that key* signed. The certificate's subject and issuer are claims made
  by the envelope itself.
* ``local-ca-pinned`` — the certificate chains to a CA bundle the verifier supplied,
  and the anchor reached is a NovaFabric local seal CA (``nova seal init``). Proves
  continuity with that one installation, across key rotations — still no external
  identity.
* ``ca-anchored`` — the certificate chains to any other anchor the verifier supplied.
  Identity assurance is whatever that CA's issuance policy gives.

The NovaFabric subject marker can only *lower* a label (an anchor carrying it reads
``local-ca-pinned``, never ``ca-anchored``), so forging the marker gains nothing.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from dataclasses import dataclass
from typing import Optional

from cryptography import x509
from cryptography.x509.oid import NameOID

from novafabric.trust.novaseal.local_identity import LOCAL_IDENTITY_ORG

IDENTITY_NONE = "none"
IDENTITY_SELF_ASSERTED = "self-asserted"
IDENTITY_LOCAL_CA_PINNED = "local-ca-pinned"
IDENTITY_CA_ANCHORED = "ca-anchored"

#: Every value ``identity_trust`` can take, weakest first.
IDENTITY_TRUST_LEVELS: tuple[str, ...] = (
    IDENTITY_NONE,
    IDENTITY_SELF_ASSERTED,
    IDENTITY_LOCAL_CA_PINNED,
    IDENTITY_CA_ANCHORED,
)

#: The one-line claim each level permits (ADR-0301 "permitted claim" table).
IDENTITY_TRUST_STATEMENTS: dict[str, str] = {
    IDENTITY_NONE: (
        "no valid signature, or a certificate not bound to the signing key; nothing "
        "about the signer is attested"
    ),
    IDENTITY_SELF_ASSERTED: (
        "proves the holder of this key signed; the key is not bound to any person, "
        "organisation or machine by anything you trust"
    ),
    IDENTITY_LOCAL_CA_PINNED: (
        "the key was certified by the NovaFabric local seal CA you supplied (continuity "
        "with that installation); still not an external identity"
    ),
    IDENTITY_CA_ANCHORED: (
        "the signer certificate chains to an anchor in the CA bundle you supplied; "
        "identity assurance is that CA's issuance policy"
    ),
}

#: CLI headline per level.
IDENTITY_TRUST_HEADLINES: dict[str, str] = {
    IDENTITY_NONE: "NONE",
    IDENTITY_SELF_ASSERTED: "SELF-ASSERTED local key",
    IDENTITY_LOCAL_CA_PINNED: "LOCAL CA PINNED (self-asserted installation)",
    IDENTITY_CA_ANCHORED: "CA-ANCHORED",
}


@dataclass(frozen=True)
class SignerCertificateInfo:
    """Description of the embedded certificate of the signature that verified.

    The certificate itself is not validated here (no anchor); see ``--ca-bundle``.
    """

    subject: str
    issuer: str
    local_seal_identity: bool
    #: SHA-256 hex of the certificate's DER — the ``keyid`` a seal's log entry records.
    fingerprint_sha256: Optional[str] = None


def is_local_seal_name(name: x509.Name) -> bool:
    """True when *name* carries the ``O=`` marker ``nova seal init`` writes."""
    return any(
        attr.value == LOCAL_IDENTITY_ORG
        for attr in name.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)
    )


#: Why an entry's certificate is not attributed to its signature.
CERT_NOT_BOUND_REASON = "certificate not bound to signing key"


def _spki_der(public_key: object) -> bytes:
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415

    return public_key.public_bytes(  # type: ignore[attr-defined, no-any-return]
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def _bound_certificate(entry: object) -> tuple[Optional[bytes], bool]:
    """``(cert DER, bound)`` for an entry whose signature already verified.

    A verified entry carrying a ``pubkey`` was checked under that key, never under
    its ``cert``: the certificate describes the signer only when its
    SubjectPublicKeyInfo DER equals the ``pubkey``'s. An entry without ``pubkey`` was
    verified under the certificate's own key, so it is bound by construction.
    ``(None, True)`` when the entry carries no certificate; ``(None, False)`` when the
    certificate cannot be parsed or is not bound.
    """
    if not isinstance(entry, dict):
        return None, True
    cert_b64 = entry.get("cert")
    if not isinstance(cert_b64, str) or not cert_b64:
        return None, True
    try:
        normalised = cert_b64.replace("-", "+").replace("_", "/")
        der = base64.b64decode(normalised + "=" * (-len(normalised) % 4))
        cert = x509.load_der_x509_certificate(der)
        pubkey_b64 = entry.get("pubkey")
        if not pubkey_b64:
            return der, True
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415

        if not isinstance(pubkey_b64, str):
            return None, False
        pub_norm = pubkey_b64.replace("-", "+").replace("_", "/")
        declared = serialization.load_pem_public_key(
            base64.b64decode(pub_norm + "=" * (-len(pub_norm) % 4))
        )
        if _spki_der(declared) != _spki_der(cert.public_key()):
            return None, False
    except (ValueError, TypeError, binascii.Error):
        return None, False
    return der, True


def unbound_certificate_entries(dsse_bytes: bytes) -> tuple[int, ...]:
    """Indices of signature entries that verify but whose certificate is not bound.

    Such an entry pairs a signature by one key with the certificate of another (for
    example a fresh key beside a genuine sealer's certificate). It fails identity
    verification (:data:`CERT_NOT_BOUND_REASON`): nothing about its certificate is
    reported, and a verifier must not call the signer's identity established while
    the envelope carries one. ``()`` when every verifying entry is bound or the
    envelope does not parse. Never raises.
    """
    if not dsse_bytes:
        return ()
    from novafabric.trust.novaseal.envelope import (  # noqa: PLC0415
        EnvelopeError,
        _b64_decode,
        _verify_signature_entry_any_pae,
        pae_candidates,
    )

    try:
        envelope = json.loads(dsse_bytes)
        candidates = pae_candidates(
            envelope.get("payloadType", ""), _b64_decode(envelope.get("payload", ""))
        )
        entries = list(envelope["signatures"])
    except (ValueError, RecursionError, KeyError, TypeError, AttributeError, EnvelopeError):
        return ()
    unbound: list[int] = []
    for index, entry in enumerate(entries):
        try:
            _verify_signature_entry_any_pae(entry, candidates)
        except (EnvelopeError, ValueError, KeyError, TypeError, AttributeError):
            continue
        _der, bound = _bound_certificate(entry)
        if not bound:
            unbound.append(index)
    return tuple(unbound)


def signer_certificate_info(dsse_bytes: bytes) -> Optional[SignerCertificateInfo]:
    """Describe the certificate of the first signature entry that verifies.

    ``None`` when no entry verifies or its certificate is absent or unparseable. Never
    raises. Reading ``signatures[0]`` regardless of whether *it* verified let a junk
    first entry carrying someone else's certificate put that name in the report while
    another entry's signature carried the envelope. A certificate not bound to the
    key the signature verified under (:func:`unbound_certificate_entries`) is never
    described.
    """
    if not dsse_bytes:
        return None
    from novafabric.trust.novaseal.envelope import (  # noqa: PLC0415
        EnvelopeError,
        _b64_decode,
        _verify_signature_entry_any_pae,
        pae_candidates,
    )

    try:
        envelope = json.loads(dsse_bytes)
        candidates = pae_candidates(
            envelope.get("payloadType", ""), _b64_decode(envelope.get("payload", ""))
        )
        der: Optional[bytes] = None
        for entry in envelope["signatures"]:
            try:
                _verify_signature_entry_any_pae(entry, candidates)
            except (EnvelopeError, ValueError, KeyError, TypeError, AttributeError):
                continue
            der, bound = _bound_certificate(entry)
            if not bound:
                continue  # a certificate of another key describes no signer
            break
        if der is None:
            return None
        cert = x509.load_der_x509_certificate(der)
    except (
        ValueError, RecursionError, KeyError, IndexError, TypeError, AttributeError,
        binascii.Error,
    ):
        return None
    return SignerCertificateInfo(
        subject=cert.subject.rfc4514_string(),
        issuer=cert.issuer.rfc4514_string(),
        local_seal_identity=is_local_seal_name(cert.subject),
        fingerprint_sha256=hashlib.sha256(der).hexdigest(),
    )


def verifying_signer_fingerprints(dsse_bytes: bytes) -> tuple[str, ...]:
    """SHA-256 fingerprints of the certificates of **every** signature entry that verifies.

    In envelope order, without repeats; ``()`` when none verifies or the envelope
    does not parse. Never raises. The sealer-log check must ask about each of them:
    asking only about the first let a key holder put a throw-away co-signature
    first, so the check asked about a key no log had seen and a forged capsule
    passed (review trust-evidence-01). An entry that verifies without a parseable
    certificate, or with a certificate not bound to its signing key, contributes
    nothing — a log is keyed by certificate fingerprint.
    """
    if not dsse_bytes:
        return ()
    from novafabric.trust.novaseal.envelope import (  # noqa: PLC0415
        EnvelopeError,
        _b64_decode,
        _verify_signature_entry_any_pae,
        pae_candidates,
    )

    try:
        envelope = json.loads(dsse_bytes)
        candidates = pae_candidates(
            envelope.get("payloadType", ""), _b64_decode(envelope.get("payload", ""))
        )
        entries = list(envelope["signatures"])
    except (ValueError, KeyError, TypeError, AttributeError, EnvelopeError, binascii.Error):
        return ()
    found: dict[str, None] = {}
    for entry in entries:
        try:
            _verify_signature_entry_any_pae(entry, candidates)
        except (EnvelopeError, ValueError, KeyError, TypeError, AttributeError, binascii.Error):
            continue
        # A certificate not bound to the key the signature verified under is not
        # this signer's: its fingerprint names someone else's log.
        der, bound = _bound_certificate(entry)
        if der is None or not bound:
            continue
        found[hashlib.sha256(der).hexdigest()] = None
    return tuple(found)


def unanchored_identity_trust(signature_ok: bool) -> str:
    """Level before any CA bundle is consulted: ``self-asserted`` or ``none``."""
    return IDENTITY_SELF_ASSERTED if signature_ok else IDENTITY_NONE


def anchored_identity_trust(anchor: Optional[x509.Certificate]) -> str:
    """Level once a verifier-supplied CA bundle validated the signer chain.

    *anchor* is the bundle certificate the chain ended at. When it cannot be identified
    (``None``) the weaker anchored level, ``local-ca-pinned``, is reported.
    """
    if anchor is not None and not is_local_seal_name(anchor.subject):
        return IDENTITY_CA_ANCHORED
    return IDENTITY_LOCAL_CA_PINNED
