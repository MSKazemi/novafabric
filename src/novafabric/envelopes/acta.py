"""Evidence Bundles as Veritas Acta signed receipts — experimental.

Format: ``draft-farley-acta-signed-receipts-04``, an individual IETF
Internet-Draft (not endorsed by the IETF), envelope shape: ``{"payload": ...,
"signature": {"alg", "kid", "sig"}}`` with an Ed25519 signature over the
RFC 8785 canonical bytes of the payload alone.

The payload is a **reference** to an Evidence Bundle — digests and identifiers,
no capsule content — under NovaFabric's own namespaced ``type``. It is not the
draft's access-decision receipt: a bundle records no policy decision, and none
is invented here. The mapping is documented in ``docs/acta-receipts.md``.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jcs  # type: ignore[import-untyped]

from novafabric._decode_error import without_document
from novafabric.envelopes.scitt import ScittError, _check_bundle, _reference_payload
from novafabric.evidence.signing import verify_with_pem

#: ``type`` member of the payload.
RECEIPT_TYPE = "novafabric:evidence-bundle"
#: Bound on a receipt read for verification.
MAX_RECEIPT_BYTES = 1024 * 1024

_SIG_HEX = re.compile(r"[0-9a-f]{128}")
_BOUND_FIELDS = (
    "bundle_id",
    "bundle_sha256",
    "manifest_hash",
    "subjects",
    "bundle_signer_fingerprints",
    "bundle_members_signed",
)
# A key inside the signed bytes must never be verified with (draft section 8.5).
_CARRIED_KEYS = ("public_key", "verification_key", "verification_jwk")


class ActaError(ValueError):
    """A receipt could not be built, or is invalid."""


class ActaUndecidableError(ActaError):
    """The check could not run; nothing was shown true or false (draft section 5.4)."""


def _bundle_reference(bundle_path: Path) -> dict[str, Any]:
    # Shared with the SCITT export, so both say the same things about one bundle.
    try:
        reference = _reference_payload(*_check_bundle(Path(bundle_path)))
    except ScittError as exc:
        raise ActaError(str(exc)) from exc
    return {field: reference[field] for field in _BOUND_FIELDS}


def _canonical(value: Any) -> bytes:
    try:
        return bytes(jcs.canonicalize(value))
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise ActaUndecidableError(f"no RFC 8785 form: {exc}") from exc


def export_evidence_bundle_receipt(
    bundle_path: Path, signer: Any, *, issued_at: datetime | None = None
) -> bytes:
    """Return a signed receipt (JSON bytes) referring to *bundle_path*.

    *signer* exposes ``sign(bytes) -> bytes`` and ``keyid: str`` and holds an
    Ed25519 key (:class:`~novafabric.evidence.signing.LocalSigner`). Its
    ``keyid`` is both ``signature.kid`` and ``payload.issuer_id``. *issued_at*
    defaults to now and must carry a time zone.

    Raises:
        ActaError: a bundle that cannot be read or does not verify, a naive
            *issued_at*, or a receipt too large to be verified.
    """
    when = issued_at or datetime.now(UTC)
    if when.tzinfo is None:
        raise ActaError("issued_at must carry a time zone")
    payload = {
        "type": RECEIPT_TYPE,
        "issued_at": when.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "issuer_id": str(signer.keyid),
        **_bundle_reference(bundle_path),
    }
    signature = signer.sign(_canonical(payload))
    receipt = json.dumps(
        {
            "payload": payload,
            "signature": {"alg": "EdDSA", "kid": str(signer.keyid), "sig": signature.hex()},
        }
    ).encode("utf-8")
    if len(receipt) > MAX_RECEIPT_BYTES:
        raise ActaError(f"the receipt would be larger than {MAX_RECEIPT_BYTES} bytes")
    return receipt


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    members = dict(pairs)
    if len(members) != len(pairs):
        raise ActaError("the receipt repeats a member name")
    return members


def verify_receipt(
    receipt: bytes, *, public_pem: bytes, bundle_path: Path | None = None
) -> dict[str, Any]:
    """Check an envelope-shape receipt offline and return its payload.

    *public_pem* is required and must come from outside the receipt. With
    *bundle_path* the receipt must be a NovaFabric bundle reference, the bundle
    must pass its own verification recipe, and every referenced field must match.

    Only the signature and, on request, the bundle are checked: not the flat
    shape, chain links, key validity windows or evidence entries.

    Raises:
        ActaUndecidableError: the check could not run.
        ActaError: the check ran and failed.
    """
    if len(receipt) > MAX_RECEIPT_BYTES:
        raise ActaUndecidableError(f"the receipt is larger than {MAX_RECEIPT_BYTES} bytes")
    try:
        envelope = json.loads(receipt, object_pairs_hook=_unique_members)
    except ActaError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ActaUndecidableError(f"not well-formed JSON: {exc}") from without_document(exc)
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
        raise ActaUndecidableError("not an envelope-shape receipt")
    payload, signature = envelope["payload"], envelope["signature"]
    if not isinstance(payload, dict) or not isinstance(signature, dict):
        raise ActaUndecidableError("not an envelope-shape receipt")
    if signature.get("alg") != "EdDSA":
        raise ActaUndecidableError(f"unsupported algorithm {signature.get('alg')!r}")
    if any(name in payload for name in _CARRIED_KEYS):
        raise ActaUndecidableError("the payload carries a key, which is not supported")
    if "signature" in payload:
        raise ActaError("the signed payload has a signature member")
    sig = signature.get("sig")
    if not isinstance(sig, str) or not _SIG_HEX.fullmatch(sig):
        raise ActaError("sig is not 128 lowercase hexadecimal characters")
    try:
        valid = verify_with_pem(public_pem, _canonical(payload), bytes.fromhex(sig))
    except ActaError:
        raise
    except ValueError as exc:
        raise ActaUndecidableError(f"unusable public key: {exc}") from exc
    if not valid:
        raise ActaError("signature verification failed")
    if "issuer_id" in payload and payload["issuer_id"] != signature.get("kid"):
        raise ActaError("issuer_id differs from signature.kid")
    if bundle_path is not None:
        if payload.get("type") != RECEIPT_TYPE:
            raise ActaError("the receipt is not an Evidence Bundle reference")
        for field, actual in _bundle_reference(bundle_path).items():
            # Compared as JSON text: ``1 == True`` in Python. A missing field differs.
            if field not in payload or json.dumps(payload[field], sort_keys=True) != json.dumps(
                actual, sort_keys=True
            ):
                raise ActaError(f"the signed {field} differs from what the bundle holds")
    return payload
