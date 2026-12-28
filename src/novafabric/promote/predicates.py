"""DSSE envelope helpers and predicate builders for the promote subsystem.

Payload types are distinct from the capsule PAYLOAD_TYPE in envelope.py so
that verify_envelope() (which hard-checks payloadType) never accidentally
accepts a promote envelope as a capsule envelope, and vice-versa.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.resources
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jcs  # type: ignore[import-untyped]
import jsonschema  # type: ignore[import-untyped]
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509 import Certificate, NameOID, load_pem_x509_certificate

from novafabric._bounded_read import read_regular_bytes
from novafabric._decode_error import without_document
from novafabric.promote.exceptions import PredicateValidationError

# Base64 helpers — one definition, shared with NovaSeal.  This module used to
# carry its own byte-identical copy of the URL-safe, unpadded pair, so the DSSE
# interop defect fixed in ``trust.novaseal.envelope`` existed here twice.
from novafabric.trust.novaseal.envelope import (
    _b64_decode,
    _b64_encode,
    _pae,
    pae_candidates,
)
from novafabric.trust.novaseal.x509_identity import (
    X509ChainError,
    load_ca_bundle,
    validate_certificate_chain,
)

# ---------------------------------------------------------------------------
# Payload type constants
# ---------------------------------------------------------------------------

PROPOSAL_PAYLOAD_TYPE = "application/vnd.novafabric.promote.proposal+json"
APPROVAL_PAYLOAD_TYPE = "application/vnd.novafabric.promote.approval+json"
POLICY_PAYLOAD_TYPE = "application/vnd.novafabric.promote.policy+json"
BYPASS_PAYLOAD_TYPE = "application/vnd.novafabric.promote.bypass+json"


# ---------------------------------------------------------------------------
# EnvelopeError (local — mirrors trust.novaseal.envelope but for promote)
# ---------------------------------------------------------------------------

class EnvelopeError(Exception):
    """Raised on DSSE creation or verification failures in promote subsystem.

    ``public_message`` is set when the message quotes a library, a path on this host or
    content nobody has vouched for yet: it is what a server may answer instead.
    """

    public_message: str | None = None

    def __init__(self, message: str, *, public_message: str | None = None) -> None:
        super().__init__(message)
        if public_message is not None:
            self.public_message = public_message


class UntrustedSignerError(EnvelopeError):
    """The signature verifies, but its certificate does not chain to a pinned trust root.

    A subclass of :class:`EnvelopeError` so every caller that already treats an invalid
    envelope as a failure fails closed on an untrusted signer too (ADR-0315).
    """


class UnusableSigningPairError(EnvelopeError):
    """The key and certificate cannot make a signature that would be accepted."""

    public_message = (
        "the key does not match the certificate, or the certificate is expired or "
        "not yet valid"
    )


class TrustBundleError(EnvelopeError):
    """The configured CA bundle cannot be used; the message names its path on this host."""

    public_message = "the configured promote CA bundle cannot be used"


# ---------------------------------------------------------------------------
# Trust root for promote signatures (ADR-0315, owner decision D3)
# ---------------------------------------------------------------------------

#: PEM bundle of CA certificates promote signers must chain to.
PROMOTE_CA_BUNDLE_ENV = "NOVAFABRIC_PROMOTE_CA_BUNDLE"
#: ``1`` accepts any self-signed certificate — development and tests only.
PROMOTE_INSECURE_ENV = "NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED"

_NO_TRUST_ROOT = (
    "no promote trust root is configured, so the signer's identity cannot be checked "
    "(the certificate inside an envelope is chosen by whoever signed it). Pass "
    f"--ca-bundle <pem> or set {PROMOTE_CA_BUNDLE_ENV}; for local development only, "
    f"--insecure-self-signed or {PROMOTE_INSECURE_ENV}=1 accepts any self-signed signer"
)


@dataclass(frozen=True)
class PromoteTrust:
    """Who may sign promote proposals, approvals, policies and bypasses.

    ``anchors`` are the pinned CA certificates a signer must chain to (validated with
    NovaSeal's offline RFC 5280 path builder). With no anchors, signatures are
    refused unless ``insecure_self_signed`` was chosen explicitly.
    """

    anchors: tuple[Certificate, ...] = ()
    insecure_self_signed: bool = False

    @classmethod
    def resolve(
        cls, ca_bundle: Path | None = None, *, insecure_self_signed: bool = False
    ) -> PromoteTrust:
        """Explicit arguments first, then ``NOVAFABRIC_PROMOTE_*`` environment variables.

        Raises:
            TrustBundleError: the CA bundle cannot be read or holds no certificate.
        """
        path = ca_bundle or (Path(p) if (p := os.environ.get(PROMOTE_CA_BUNDLE_ENV)) else None)
        insecure = insecure_self_signed or os.environ.get(PROMOTE_INSECURE_ENV) == "1"
        if path is None:
            return cls((), insecure)
        try:
            anchors = load_ca_bundle(read_regular_bytes(path))
        except (OSError, X509ChainError) as exc:
            raise TrustBundleError(f"promote CA bundle {path}: {exc}") from exc
        if not anchors:
            raise TrustBundleError(f"promote CA bundle {path} holds no certificate")
        return cls(tuple(anchors), insecure)

    def require(self) -> None:
        """Raise :class:`UntrustedSignerError` when no signer could ever be accepted."""
        if not self.anchors and not self.insecure_self_signed:
            raise UntrustedSignerError(_NO_TRUST_ROOT)

    def check(self, cert: Certificate) -> None:
        """Raise :class:`UntrustedSignerError` unless ``cert`` is an acceptable signer."""
        if self.anchors:
            result = validate_certificate_chain(cert, self.anchors)
            if not result.valid:
                raise UntrustedSignerError(
                    f"signer certificate does not chain to the promote trust root: "
                    f"{result.reason}",
                    # The reason can name the untrusted certificate's own subject.
                    public_message="signer certificate does not chain to the promote trust root",
                )
            return
        if not self.insecure_self_signed:
            raise UntrustedSignerError(_NO_TRUST_ROOT)


# PAE — Pre-Authentication Encoding: defined once, in
# ``trust/novaseal/envelope.py`` (DSSE v1 for signing; the pre-v0.103 legacy form is
# accepted on verification only). This module used to carry a byte-identical copy of
# the non-standard legacy encoder.




# ---------------------------------------------------------------------------
# Key / cert loading
# ---------------------------------------------------------------------------

def _load_private_key(key_path: Path) -> ec.EllipticCurvePrivateKey:
    pem = read_regular_bytes(key_path)
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise EnvelopeError(
            f"Key at {key_path} is not an EC private key (got {type(key).__name__})"
        )
    if not isinstance(key.curve, ec.SECP256R1):
        raise EnvelopeError(
            f"Key at {key_path} uses {key.curve.name}; promote subsystem requires P-256"
        )
    return key


def _load_cert(cert_path: Path) -> Any:
    pem = read_regular_bytes(cert_path)
    return load_pem_x509_certificate(pem)


#: How far ahead a certificate's start may be and still sign: the host that issued it
#: and this one need not agree on the time. Expiry gets no such allowance.
_NOT_BEFORE_CLOCK_SKEW = timedelta(minutes=5)


def _require_usable_pair(key: ec.EllipticCurvePrivateKey, cert: Certificate) -> None:
    """Refuse a key that is not the certificate's, an expired certificate, and one
    that starts more than :data:`_NOT_BEFORE_CLOCK_SKEW` from now."""
    spki = serialization.PublicFormat.SubjectPublicKeyInfo
    der = serialization.Encoding.DER
    if key.public_key().public_bytes(der, spki) != cert.public_key().public_bytes(der, spki):
        raise UnusableSigningPairError(
            "the private key does not match the certificate, so the signature would "
            "not verify"
        )
    now = datetime.now(UTC)
    if now > cert.not_valid_after_utc:
        raise UnusableSigningPairError(
            f"the certificate expired at {cert.not_valid_after_utc.isoformat()}"
        )
    if now + _NOT_BEFORE_CLOCK_SKEW < cert.not_valid_before_utc:
        raise UnusableSigningPairError(
            f"the certificate is not valid before {cert.not_valid_before_utc.isoformat()}"
        )


def _der_to_pem_cert(der: bytes) -> bytes:
    b64 = base64.b64encode(der).decode("ascii")
    lines = "\n".join(b64[i : i + 64] for i in range(0, len(b64), 64))
    return f"-----BEGIN CERTIFICATE-----\n{lines}\n-----END CERTIFICATE-----\n".encode()


def _cert_subject(cert: Any) -> str:
    """Extract CN from cert, falling back to email SAN."""
    attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    if attrs:
        return str(attrs[0].value)
    # Fallback: email SAN — only reached with non-CN certs (e.g. Fulcio OIDC certs)
    from cryptography.x509 import RFC822Name, SubjectAlternativeName
    try:
        san = cert.extensions.get_extension_for_class(SubjectAlternativeName)
        emails = san.value.get_values_for_type(RFC822Name)
        if emails:
            return str(emails[0])
    except Exception:
        pass
    return str(cert.subject.rfc4514_string())


# ---------------------------------------------------------------------------
# DSSE sign / verify (promote-specific)
# ---------------------------------------------------------------------------

def sign_promote_envelope(
    payload: bytes,
    payload_type: str,
    key_path: Path,
    cert_path: Path,
    *,
    require_usable_pair: bool = True,
) -> bytes:
    """Sign *payload* with the given payload_type and return DSSE JSON bytes.

    Args:
        payload:      Raw predicate bytes (UTF-8 JSON).
        payload_type: One of PROPOSAL_PAYLOAD_TYPE / APPROVAL_PAYLOAD_TYPE / POLICY_PAYLOAD_TYPE.
        key_path:     Path to ECDSA P-256 PEM private key.
        cert_path:    Path to X.509 PEM certificate.
        require_usable_pair: Refuse, before signing, a key that does not match the
                      certificate and a certificate that is expired or not yet valid
                      (allowing a few minutes of clock skew). Only a test of
                      verification has a reason to turn it off.

    Returns:
        JSON bytes of the DSSE envelope.

    Raises:
        UnusableSigningPairError: the pair cannot make an acceptable signature.
        EnvelopeError: the key or certificate cannot be loaded, or signing failed.
    """
    try:
        private_key = _load_private_key(key_path)
        cert = _load_cert(cert_path)
        cert_der = cert.public_bytes(serialization.Encoding.DER)
    except (ValueError, TypeError, OSError) as exc:
        raise EnvelopeError(f"Failed to load signing material: {exc}") from exc

    if require_usable_pair:
        _require_usable_pair(private_key, cert)

    pae = _pae(payload_type, payload)

    try:
        signature = private_key.sign(pae, ec.ECDSA(hashes.SHA256()))
    except Exception as exc:  # pragma: no cover
        raise EnvelopeError(f"Signing failed: {exc}") from exc

    keyid = hashlib.sha256(cert_der).hexdigest()
    envelope = {
        "payload": _b64_encode(payload),
        "payloadType": payload_type,
        "signatures": [
            {
                "keyid": keyid,
                "sig": _b64_encode(signature),
                "cert": _b64_encode(cert_der),
            }
        ],
    }
    return json.dumps(envelope, separators=(",", ":")).encode("utf-8")


def verify_promote_envelope(
    envelope_bytes: bytes,
    expected_payload_type: str,
    *,
    trust: PromoteTrust | None = None,
) -> tuple[bytes, str]:
    """Verify a promote DSSE envelope and that its signer is trusted (ADR-0315).

    Args:
        envelope_bytes:       JSON bytes of the DSSE envelope.
        expected_payload_type: Must match the envelope's payloadType.
        trust:                Who may sign; ``None`` resolves it from the
                              ``NOVAFABRIC_PROMOTE_*`` environment, which refuses every
                              signer when nothing is configured.

    Returns:
        Tuple of (payload_bytes, cert_subject).

    Raises:
        EnvelopeError: if malformed, signature invalid, or payload type mismatch.
    """
    try:
        env = json.loads(envelope_bytes)
    except (ValueError, RecursionError) as exc:
        raise EnvelopeError(
            f"Envelope is not valid JSON: {exc}", public_message="Envelope is not valid JSON"
        ) from without_document(exc)
    if not isinstance(env, dict):
        raise EnvelopeError("Envelope is not a JSON object")

    payload_b64 = env.get("payload", "")
    payload_type = env.get("payloadType", "")
    sigs = env.get("signatures", [])

    if not sigs:
        raise EnvelopeError("Envelope has no signatures")
    if not isinstance(sigs, list) or not isinstance(sigs[0], dict):
        raise EnvelopeError("Envelope signatures are malformed")
    if trust is None:
        trust = PromoteTrust.resolve()

    if payload_type != expected_payload_type:
        raise EnvelopeError(
            f"Unexpected payloadType {payload_type!r}; expected {expected_payload_type!r}",
            public_message=f"Unexpected payloadType; expected {expected_payload_type!r}",
        )

    sig_entry = sigs[0]
    try:
        payload = _b64_decode(payload_b64)
        sig_bytes = _b64_decode(sig_entry.get("sig", ""))
        cert_der = _b64_decode(sig_entry.get("cert", ""))
    except (AttributeError, TypeError, ValueError) as exc:
        raise EnvelopeError(
            f"Envelope fields are not base64 text: {exc}",
            public_message="Envelope fields are not base64 text",
        ) from exc

    try:
        cert = load_pem_x509_certificate(_der_to_pem_cert(cert_der))
        public_key = cert.public_key()
    except Exception as exc:
        raise EnvelopeError(
            f"Failed to load cert from envelope: {exc}",
            public_message="Failed to load cert from envelope",
        ) from exc

    if not isinstance(public_key, ec.EllipticCurvePublicKey):  # pragma: no cover
        raise EnvelopeError("Cert key is not an EC public key")

    # DSSE v1 PAE first; envelopes signed through v0.102.x used the legacy PAE.
    for _encoding, pae in pae_candidates(payload_type, payload):
        try:
            public_key.verify(sig_bytes, pae, ec.ECDSA(hashes.SHA256()))
        except InvalidSignature:
            continue
        except Exception as exc:  # pragma: no cover
            raise EnvelopeError(
                f"DSSE signature verification error: {exc}",
                public_message="DSSE signature verification error",
            ) from exc
        break
    else:
        raise EnvelopeError("DSSE signature verification failed: signature mismatch")

    trust.check(cert)
    subject = _cert_subject(cert)
    return payload, subject


def envelope_signer_key(envelope_bytes: bytes) -> bytes:
    """The signer's public key (DER ``SubjectPublicKeyInfo``) of a promote envelope.

    Call it only on an envelope :func:`verify_promote_envelope` accepted. One key can
    hold certificates under several names, so the subject alone does not tell two
    signers apart.
    """
    entry = json.loads(envelope_bytes)["signatures"][0]
    cert = load_pem_x509_certificate(_der_to_pem_cert(_b64_decode(entry["cert"])))
    return cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


# ---------------------------------------------------------------------------
# Predicate builders
# ---------------------------------------------------------------------------

def build_proposal_predicate(
    capsule_id: str,
    capsule_digest_hex: str,
    target_env: str,
    justification: str,
    proposer_subject: str,
    policy_version: str,
) -> dict[str, Any]:
    """Build a proposal predicate dict."""
    return {
        "role": "proposer",
        "capsule_id": capsule_id,
        "capsule_digest": {"sha256": capsule_digest_hex},
        "target_environment": target_env,
        "justification": justification,
        "proposer_subject": proposer_subject,
        "policy_version": policy_version,
        "timestamp": datetime.now(UTC).isoformat(),
    }


def envelope_digest(envelope_bytes: bytes) -> str:
    """SHA-256 of an envelope's canonical JSON (RFC 8785); ValueError when it has none."""
    return hashlib.sha256(jcs.canonicalize(json.loads(envelope_bytes))).hexdigest()


def build_approval_predicate(
    proposal_envelope_bytes: bytes,
    decision: str,
    approver_subject: str,
    justification: str | None = None,
) -> dict[str, Any]:
    """Build an approval predicate dict.

    proposal_digest is SHA-256 of JCS-canonicalized proposal envelope bytes.
    """
    predicate: dict[str, Any] = {
        "role": "approver",
        "proposal_digest": {"sha256": envelope_digest(proposal_envelope_bytes)},
        "decision": decision,
        "approver_subject": approver_subject,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    if justification is not None:
        predicate["justification"] = justification
    return predicate


#: ``notification_status`` when at least one channel is configured at signing time.
NOTIFICATION_PENDING = "pending"
#: ``notification_status`` when no channel is configured.
NOTIFICATION_NOT_CONFIGURED = "not_configured"


def bypass_notification_fields(
    channels: list[str], recipients: list[str] | None = None
) -> dict[str, Any]:
    """``notification_sent_to`` / ``notification_status`` for a bypass about to be signed.

    The signature is made before delivery, so it covers the *configuration*, never
    a delivery: ``pending`` when *channels* is non-empty, ``not_configured``
    otherwise. Never ``sent`` — the outcome is recorded afterwards in the
    ``seal.bypass.notify`` audit entry. *recipients* (``--notify`` addresses) are
    listed as ``mailto:<addr>`` after the channels; they do not make the status
    ``pending``, because NovaFabric sends no email itself.
    """
    sent_to = list(channels) + [f"mailto:{r}" for r in (recipients or [])]
    status = NOTIFICATION_PENDING if channels else NOTIFICATION_NOT_CONFIGURED
    return {"notification_sent_to": sent_to, "notification_status": status}


def build_bypass_predicate(
    capsule_id: str,
    capsule_digest_hex: str,
    target_environment: str,
    bypass_reason: str,
    bypass_authorized_by: str,
    valid_until: str,
    notification_sent_to: list[str],
    notification_status: str = "not_configured",
    issued_at: str | None = None,
) -> dict[str, Any]:
    """Build the bypass predicate dict (validate against promote_bypass_v1.json).

    *issued_at* is when the bypass starts (ISO 8601, default: now). It is signed
    with ``valid_until``, so the verifier can hold the window to the policy.
    """
    return {
        "bypass_reason": bypass_reason,
        "capsule_id": capsule_id,
        "capsule_digest": {"sha256": capsule_digest_hex},
        "target_environment": target_environment,
        "bypass_authorized_by": bypass_authorized_by,
        "valid_until": valid_until,
        "issued_at": issued_at or datetime.now(UTC).isoformat(),
        "notification_sent_to": notification_sent_to,
        "notification_status": notification_status,
    }


def build_policy_predicate(
    proposer_key_ids: list[str],
    approver_key_ids: list[str],
    bypass_valid_duration_hours: int = 24,
) -> dict[str, Any]:
    """Build a policy predicate dict."""
    return {
        "proposer_key_ids": proposer_key_ids,
        "approver_key_ids": approver_key_ids,
        "self_approval": False,
        "approval_threshold": 1,
        "bypass_valid_duration_hours": bypass_valid_duration_hours,
    }


def bypass_limit(hours: object) -> timedelta | None:
    """A policy's ``bypass_valid_duration_hours`` as a duration, or None when it is unusable.

    JSON as Python reads it can hold ``NaN``, ``Infinity`` or a number no duration can
    hold. None of them limits a window.
    """
    if isinstance(hours, bool) or not isinstance(hours, int | float):
        return None
    try:
        return timedelta(hours=hours)
    except (OverflowError, ValueError):
        return None


def stored_bypass_limit_hours(policy_json: str) -> float | None:
    """``bypass_valid_duration_hours`` of a stored policy, or None when no usable one is read.

    No signature is checked, so the value may only be used to refuse something.
    That never refuses a bypass ``verify_sod`` would honour: it reads the same
    latest policy, and honours no bypass at all when that policy does not verify.
    """
    try:
        policy = json.loads(policy_json)
        if "payloadType" in policy and "payload" in policy:
            if policy["payloadType"] != POLICY_PAYLOAD_TYPE:
                return None
            policy = json.loads(_b64_decode(policy["payload"]))
        hours = policy["bypass_valid_duration_hours"]
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return None
    if not isinstance(hours, int | float) or bypass_limit(hours) is None:
        return None
    return hours


#: Levels of nesting a policy may have to be shown. A policy has two; a JSON answer has a
#: limit of its own, a few hundred.
_MAX_POLICY_DEPTH = 64


def _nested_deeper(value: object, levels: int) -> bool:
    if not isinstance(value, dict | list):
        return False
    inner = value.values() if isinstance(value, dict) else value
    return levels == 0 or any(_nested_deeper(item, levels - 1) for item in inner)


def stored_policy_predicate(policy_json: str) -> dict[str, Any]:
    """The predicate of a stored policy, raw or in a DSSE envelope, to show it.

    No signature is checked and the policy is not judged: ``verify_sod`` does both.

    Raises:
        ValueError: it is not a JSON object, or one that no HTTP answer can carry.
    """
    try:
        policy = json.loads(policy_json)
        if isinstance(policy, dict) and "payloadType" in policy and "payload" in policy:
            if not isinstance(policy["payload"], str):
                raise ValueError("the payload of the policy envelope is not text")
            policy = json.loads(_b64_decode(policy["payload"]))
    except RecursionError as exc:
        raise ValueError("the policy is nested too deeply") from exc
    if not isinstance(policy, dict):
        raise ValueError(f"the policy is not a JSON object but {type(policy).__name__}")
    if _nested_deeper(policy, _MAX_POLICY_DEPTH):
        raise ValueError(f"the policy is nested deeper than {_MAX_POLICY_DEPTH} levels")
    json.dumps(policy, ensure_ascii=False).encode("utf-8")  # a lone surrogate is a ValueError
    return policy


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

def validate_predicate(schema_name: str, predicate: dict[str, Any]) -> None:
    """Validate *predicate* against the named JSON schema.

    Args:
        schema_name: filename (e.g. "promote_proposal_v1.json")
        predicate:   dict to validate

    Raises:
        PredicateValidationError: on validation failure
    """
    try:
        data = (
            importlib.resources.files("novafabric.schemas")
            .joinpath(schema_name)
            .read_text(encoding="utf-8")
        )
        schema = json.loads(data)
    except (FileNotFoundError, ModuleNotFoundError) as exc:
        raise PredicateValidationError(f"Schema not found: {schema_name}") from exc

    try:
        jsonschema.validate(predicate, schema)
    except jsonschema.ValidationError as exc:
        raise PredicateValidationError(str(exc.message)) from exc
