"""RFC 3161 TSA certificate chain depth validation (ADR-0070).

Implements ``verify_tsa_cert_chain()`` which:
  1. Extracts the certificates embedded in the TimeStampToken CMS SignedData
     using the ``cryptography`` library, and identifies the TSA signing
     certificate among them by what it is for, never by its position:
     the one certificate whose extendedKeyUsage is id-kp-timeStamping; else
     the one non-CA certificate whose keyUsage allows digitalSignature or
     nonRepudiation; else the only certificate in the token. No candidate, or
     more than one, is a failure.
  2. Walks the chain from the signer toward a self-signed root, up to
     ``max_depth`` certificates, and **verifies every link's signature** under
     its issuer's public key (and the root's self-signature).
  3. Returns a ``CertChainResult`` dataclass describing the outcome.

``valid=True`` means: every certificate on the path was signed by the next
one, ending at a self-signed root that is itself embedded in the token. An
issuer that is not embedded, a signature that does not verify, or a signer
that cannot be identified is ``valid=False`` with a named reason — a chain
that could not be checked is never reported valid. It does **not** mean the
root is trusted: that needs an operator trust anchor
(:func:`~novafabric.trust.novaseal.tsa_trust.verify_tsa_trust_chain`).

Degraded mode:
  If ``cryptography`` is not importable or the TSR cannot be parsed, the
  function returns ``CertChainResult(valid=False, ..., error=<reason>)``.
  This is consistent with the existing pattern in ``timestamp.py``.

Design decisions (ADR-0070):
  - Only certificates embedded in the TSR itself are used for chain
    building.  No external trust-store lookup is performed here; that
    belongs to a separate trust-anchor validation layer.
  - The chain depth limit prevents pathologically deep chains from causing
    unbounded loops.
  - EKU (id-kp-timeStamping = 1.3.6.1.5.5.7.3.8) is used to identify the
    signing certificate and reported in CertChainResult, but its absence is
    not fatal by itself (keyUsage, or a token carrying a single certificate,
    still identifies the signer) — self-signed test TSAs often omit it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cryptography.x509 import Certificate

logger = logging.getLogger(__name__)

# OID for id-kp-timeStamping (RFC 3161 §2.3, RFC 5280 §4.2.1.12)
_EKU_TIMESTAMPING_OID = "1.3.6.1.5.5.7.3.8"


def _has_timestamping_eku(cert: Certificate) -> bool:
    from cryptography import x509

    try:
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except (x509.ExtensionNotFound, ValueError):
        return False
    return any(u.dotted_string == _EKU_TIMESTAMPING_OID for u in eku)


def _is_ca(cert: Certificate) -> bool:
    from cryptography import x509

    try:
        return bool(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except (x509.ExtensionNotFound, ValueError):
        return False


def _is_signing_leaf(cert: Certificate) -> bool:
    """A non-CA certificate whose keyUsage allows digitalSignature or nonRepudiation."""
    from cryptography import x509

    if _is_ca(cert):
        return False
    try:
        usage = cert.extensions.get_extension_for_class(x509.KeyUsage).value
    except (x509.ExtensionNotFound, ValueError):
        return False
    return bool(usage.digital_signature or usage.content_commitment) and not usage.key_cert_sign


def _identify_signer(certs: list[Certificate]) -> tuple[Certificate | None, str]:
    """The TSA signing certificate, by purpose (EKU, then keyUsage), never by position.

    Returns ``(cert, "")`` or ``(None, reason)``.
    """
    for label, candidates in (
        ("id-kp-timeStamping extendedKeyUsage", [c for c in certs if _has_timestamping_eku(c)]),
        ("signing keyUsage", [c for c in certs if _is_signing_leaf(c)]),
    ):
        if len(candidates) == 1:
            return candidates[0], ""
        if len(candidates) > 1:
            return None, (
                f"cannot identify the TSA signing certificate: {len(candidates)} "
                f"certificates carry {label}"
            )
    if len(certs) == 1:
        return certs[0], ""
    return None, (
        f"cannot identify the TSA signing certificate among {len(certs)} certificates "
        "(none carries id-kp-timeStamping or a signing keyUsage)"
    )


def _signed_by(cert: Certificate, issuer: Certificate) -> bool:
    """True when *cert*'s signature verifies under *issuer*'s public key (names must match)."""
    from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm

    try:
        # cryptography >= 40 (the project floor is 48): checks the issuer name
        # and the signature with the certificate's own hash and padding.
        cert.verify_directly_issued_by(issuer)
    except (InvalidSignature, UnsupportedAlgorithm, ValueError, TypeError):
        return False
    return True


@dataclass
class CertChainResult:
    """Result of ``verify_tsa_cert_chain()``.

    Attributes:
        valid:          Overall validity of the chain check.
        depth:          Number of certificates traversed (1 = leaf only).
        subject:        RFC 4514 subject DN of the TSA signing certificate.
        issuer:         RFC 4514 issuer DN of the TSA signing certificate.
        eku_present:    True if id-kp-timeStamping EKU is in the signing cert.
        self_signed:    True if issuer == subject on the TSA signing cert.
        chain_subjects: DNs of all certificates in the traversed chain.
        error:          Human-readable error string, or None on success.
        signature_failure: True when a certificate on the path carries a
                        signature that does not verify under its issuer's key
                        (the chain is forged or corrupted, not merely
                        incomplete). Additive; False for every other outcome.
    """

    valid: bool
    depth: int
    subject: str
    issuer: str
    eku_present: bool = False
    self_signed: bool = False
    chain_subjects: list[str] = field(default_factory=list)
    error: str | None = None
    signature_failure: bool = False


def verify_tsa_cert_chain(
    tsr_bytes: bytes,
    max_depth: int = 4,
) -> CertChainResult:
    """Validate the TSA signing certificate chain embedded in a TSR.

    Parses the RFC 3161 TimeStampResponse, extracts all certificates from
    the TimeStampToken CMS SignedData, identifies the TSA signing cert by its
    purpose, then walks from it toward a self-signed root up to *max_depth*
    levels, verifying each certificate's signature under its issuer's key.
    ``valid`` is ``True`` only when every link on the path was verified.

    Args:
        tsr_bytes: DER-encoded RFC 3161 TimeStampResponse.
        max_depth: Maximum chain depth to traverse (default 4).

    Returns:
        ``CertChainResult`` describing validity, depth, subject/issuer DNs,
        EKU presence, and any error reason.

    Raises:
        Nothing.  All failures are captured in ``CertChainResult.error``.
    """
    _EMPTY = CertChainResult(
        valid=False,
        depth=0,
        subject="",
        issuer="",
        error="unknown error",
    )

    if not tsr_bytes:
        return CertChainResult(
            valid=False,
            depth=0,
            subject="",
            issuer="",
            error="empty TSR bytes",
        )

    try:
        from cryptography.hazmat.primitives.serialization.pkcs7 import (
            load_der_pkcs7_certificates as _load_certs,
        )
    except ImportError:
        return CertChainResult(
            valid=False,
            depth=0,
            subject="",
            issuer="",
            error="cryptography package not available",
        )

    # Step 1: extract the TimeStampToken ContentInfo raw TLV.
    # Reuse the DER helper from timestamp.py to avoid duplicating logic.
    try:
        from novafabric.trust.novaseal.timestamp import _extract_token_raw
    except ImportError:
        return CertChainResult(
            valid=False,
            depth=0,
            subject="",
            issuer="",
            error="could not import _extract_token_raw from timestamp",
        )

    token_raw = _extract_token_raw(tsr_bytes)
    if token_raw is None:
        return CertChainResult(
            valid=False,
            depth=0,
            subject="",
            issuer="",
            error="TimeStampToken absent or unparseable",
        )

    # Step 2: load all certificates embedded in the CMS SignedData.
    try:
        certs = _load_certs(token_raw)
    except Exception as exc:
        return CertChainResult(
            valid=False,
            depth=0,
            subject="",
            issuer="",
            error=f"cert extraction failed: {exc}",
        )

    if not certs:
        return CertChainResult(
            valid=False,
            depth=0,
            subject="",
            issuer="",
            error="no certificates in TimeStampToken",
        )

    # Step 3: identify the TSA signing certificate by purpose, not position
    # (a CMS certificate SET has no defined order).
    signing_cert, why_not = _identify_signer(list(certs))
    if signing_cert is None:
        return CertChainResult(valid=False, depth=0, subject="", issuer="", error=why_not)
    subject_dn = signing_cert.subject.rfc4514_string()
    issuer_dn = signing_cert.issuer.rfc4514_string()
    is_self_signed = signing_cert.subject == signing_cert.issuer

    # Step 4: report EKU presence (identification above already used it).
    eku_present = _has_timestamping_eku(signing_cert)
    if not eku_present:
        logger.debug(
            "verify_tsa_cert_chain: id-kp-timeStamping EKU absent from signing cert %s",
            subject_dn,
        )

    # Step 5: walk the chain, verifying every signature on the way.
    chain_subjects: list[str] = [subject_dn]
    depth = 1

    def _fail(error: str, *, signature_failure: bool = False) -> CertChainResult:
        return CertChainResult(
            valid=False,
            depth=depth,
            subject=subject_dn,
            issuer=issuer_dn,
            eku_present=eku_present,
            self_signed=is_self_signed,
            chain_subjects=list(chain_subjects),
            error=error,
            signature_failure=signature_failure,
        )

    current = signing_cert
    while True:
        current_dn = current.subject.rfc4514_string()
        if current.subject == current.issuer:
            # Reached a self-issued certificate: it must be self-signed.
            if not _signed_by(current, current):
                return _fail(
                    f"self-signature of {current_dn!r} does not verify", signature_failure=True
                )
            break
        if depth >= max_depth:
            return _fail(f"certificate chain depth {depth} exceeds max_depth={max_depth}")
        candidates = [c for c in certs if c.subject == current.issuer and c is not current]
        if not candidates:
            return _fail(
                f"issuer {current.issuer.rfc4514_string()!r} of {current_dn!r} is not "
                "embedded in the TSR; its signature cannot be checked"
            )
        parent = next((c for c in candidates if _signed_by(current, c)), None)
        if parent is None:
            return _fail(
                f"signature of {current_dn!r} does not verify under its issuer "
                f"{current.issuer.rfc4514_string()!r}",
                signature_failure=True,
            )
        parent_dn = parent.subject.rfc4514_string()
        if parent_dn in chain_subjects:
            return _fail(f"certificate chain cycle detected at {parent_dn!r}")
        chain_subjects.append(parent_dn)
        depth += 1
        current = parent

    return CertChainResult(
        valid=True,
        depth=depth,
        subject=subject_dn,
        issuer=issuer_dn,
        eku_present=eku_present,
        self_signed=is_self_signed,
        chain_subjects=chain_subjects,
        error=None,
    )
