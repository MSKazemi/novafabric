"""A signed promotion approval (``nova seal approve``), read for an incident handover.

The record is the one NovaFabric already signs: a DSSE envelope with the approver's X.509
certificate, checked against the promotion trust root (ADR-0315). Nothing is signed here.
The approver is told apart by a key fingerprint, never by name: a certificate's subject is
often a person's name or e-mail address, and a handover is read by other people.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from novafabric.evidence.selection import RepeatedKeyError, _unique_keys

#: An approval is one signature and a certificate: a few kilobytes.
MAX_APPROVAL_BYTES = 1 << 20
_DECISIONS = ("approved", "rejected")
_SHA256 = re.compile(r"[0-9a-f]{64}")
#: A named pipe must not block the read.
_OPEN = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)


class ApprovalRecordError(ValueError):
    """The file is not an approval whose signature can be accepted."""


@dataclass(frozen=True)
class ApprovalRecord:
    """What the signature covers, and how far the signer's key was checked."""

    sha256: str
    decision: str
    signed_at: str
    proposal_sha256: str
    approver_fingerprint: str
    signer_trust: str


def _read_bytes(path: Path) -> bytes:
    try:
        with os.fdopen(os.open(path, _OPEN), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ApprovalRecordError("it is not a regular file")
            data = handle.read(MAX_APPROVAL_BYTES + 1)
    except OSError as exc:
        raise ApprovalRecordError(
            f"it cannot be read: {exc.strerror or type(exc).__name__}"
        ) from exc
    if len(data) > MAX_APPROVAL_BYTES:
        raise ApprovalRecordError(f"it is larger than {MAX_APPROVAL_BYTES} bytes")
    return data


def _envelope(data: bytes) -> bytes:
    """The DSSE envelope in *data*: the bare one, or the file the bundle store writes."""
    try:
        document = json.loads(data, object_pairs_hook=_unique_keys)
        if isinstance(document, dict) and isinstance(document.get("envelope"), str):
            data = str(document["envelope"]).encode("utf-8")
            json.loads(data, object_pairs_hook=_unique_keys)
    except RepeatedKeyError as exc:
        raise ApprovalRecordError(str(exc)) from exc
    except (ValueError, RecursionError) as exc:
        raise ApprovalRecordError("it is not a signed approval: not JSON") from exc
    return data


def read_approval(path: Path) -> ApprovalRecord:
    """The verified facts of the approval at *path*.

    With no promotion trust root the signature is checked under the certificate the file
    carries and the record says ``unanchored``: anybody can make such a certificate.

    Raises:
        ApprovalRecordError: the file cannot be read, the signature does not verify, the
            signer is outside the configured trust root, or the signed text is not an
            approval. Messages hold nothing of the certificate.
    """
    # Here, not at the top: the CLI imports the handover module to start.
    from novafabric.promote.predicates import (  # noqa: PLC0415
        APPROVAL_PAYLOAD_TYPE,
        EnvelopeError,
        PromoteTrust,
        TrustBundleError,
        envelope_signer_key,
        verify_promote_envelope,
    )

    data = _read_bytes(path)
    envelope = _envelope(data)
    try:
        trust = PromoteTrust.resolve()
    except TrustBundleError as exc:
        raise ApprovalRecordError(str(exc)) from exc
    anchored = bool(trust.anchors)
    if not anchored:
        trust = PromoteTrust(insecure_self_signed=True)
    try:
        payload, _subject = verify_promote_envelope(envelope, APPROVAL_PAYLOAD_TYPE, trust=trust)
        key = envelope_signer_key(envelope)
        predicate = json.loads(payload, object_pairs_hook=_unique_keys)
    except EnvelopeError as exc:
        raise ApprovalRecordError(exc.public_message or str(exc)) from exc
    except RepeatedKeyError as exc:
        raise ApprovalRecordError(str(exc)) from exc
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise ApprovalRecordError("it is not a signed approval: its content is damaged") from exc

    if not isinstance(predicate, dict) or predicate.get("role") != "approver":
        raise ApprovalRecordError("it is not a signed approval: it names no approver role")
    decision = predicate.get("decision")
    if decision not in _DECISIONS:
        raise ApprovalRecordError("its decision is not approved or rejected")
    # Parsed and written again, so that no other words travel in this field.
    try:
        signed_at = datetime.fromisoformat(predicate["timestamp"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ApprovalRecordError("it names no time with a time zone") from exc
    if signed_at.tzinfo is None:
        raise ApprovalRecordError("it names no time with a time zone")
    proposal = predicate.get("proposal_digest")
    proposal_sha256 = proposal.get("sha256") if isinstance(proposal, dict) else None
    if not isinstance(proposal_sha256, str) or not _SHA256.fullmatch(proposal_sha256):
        raise ApprovalRecordError("it names no proposal digest")
    return ApprovalRecord(
        sha256=hashlib.sha256(data).hexdigest(),
        decision=decision,
        signed_at=signed_at.isoformat(),
        proposal_sha256=proposal_sha256,
        approver_fingerprint=f"sha256:{hashlib.sha256(key).hexdigest()}",
        signer_trust="anchored" if anchored else "unanchored",
    )
