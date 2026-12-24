"""Evidence Bundles as SCITT Signed Statements (RFC 9943) — experimental.

A Signed Statement is a COSE_Sign1 message (RFC 9052). The one built here carries
a small JSON **reference** to an Evidence Bundle — digests and identifiers — and
no capsule content, so registering it with a Transparency Service discloses no
prompts, outputs or files. The bundle itself travels separately and is checked
against the statement by digest.

Scope: building and verifying the Issuer's Signed Statement, offline. Nothing
here registers a statement with a Transparency Service or verifies a Receipt.
The mapping is documented in ``docs/scitt-signed-statements.md``.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import zipfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from novafabric._decode_error import without_document
from novafabric.envelopes import _cbor
from novafabric.evidence.bundle_verify import (
    DEFAULT_MAX_MEMBERS,
    DEFAULT_MAX_UNCOMPRESSED_BYTES,
    BundleVerification,
    verify_bundle_archive,
)
from novafabric.evidence.signing import verify_with_pem

#: ``type`` of the JSON payload.
STATEMENT_TYPE = "https://novafabric.ai/scitt/evidence-bundle-reference/v0"
#: ``type`` signed by v0.111.0 and the releases after it that wrote the ``.io`` spelling.
#: Accepted by verification so those statements keep verifying; never written.
EARLIER_STATEMENT_TYPE = "https://novafabric.io/scitt/evidence-bundle-reference/v0"
#: COSE ``content type`` (header 3) of that payload.
CONTENT_TYPE = "application/vnd.novafabric.evidence-bundle-reference+json"

#: COSE algorithm identifiers accepted for an Ed25519 key: the fully-specified
#: ``Ed25519`` (-19, RFC 9864) and the older ``EdDSA`` (-8) it deprecates.
ALG_ED25519 = -19
ALG_EDDSA = -8

_ALG, _CRIT, _CTY, _KID, _CWT_CLAIMS, _RECEIPTS = 1, 2, 3, 4, 15, 394
_ISS, _SUB = 1, 2
_COSE_SIGN1_TAG = 18
_UNDERSTOOD = {_ALG, _CRIT, _CTY, _KID, _CWT_CLAIMS}
#: Bound on a statement read for verification (Receipts included).
MAX_STATEMENT_BYTES = 1024 * 1024


class ScittError(ValueError):
    """A Signed Statement could not be built, or does not verify."""


@dataclass(frozen=True)
class StatementVerification:
    """What a successfully verified Signed Statement says."""

    issuer: str
    subject: str
    key_id: bytes
    payload: dict[str, Any]
    #: True when the Evidence Bundle was supplied, matched and verified.
    bundle_checked: bool
    #: Receipts attached in the unprotected header. They are NOT verified here.
    unverified_receipts: int


@contextmanager
def _open_bundle(path: Path) -> Iterator[BinaryIO]:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    # ValueError: a name the system cannot express (embedded NUL, lone surrogate).
    except (OSError, ValueError) as exc:
        raise ScittError(f"cannot open the Evidence Bundle {path}: {exc}") from exc
    # Before fdopen, which raises its own error for a directory and leaves *fd* open.
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ScittError(f"{path} is not a regular file")
    with os.fdopen(fd, "rb") as handle:
        yield handle


def _check_bundle(
    path: Path, *, trusted_public_pems: Sequence[bytes] = ()
) -> tuple[str, BundleVerification]:
    """``(sha256 of the file, verification)`` for one bundle, read from one handle."""
    with _open_bundle(path) as handle:
        # Hash the open handle, not the name, so both answers are about one file.
        hasher = hashlib.sha256()
        while chunk := handle.read(1 << 20):
            hasher.update(chunk)
        digest = "sha256:" + hasher.hexdigest()
        handle.seek(0)
        try:
            with zipfile.ZipFile(handle) as zf:
                outcome = verify_bundle_archive(
                    zf,
                    trusted_public_pems=trusted_public_pems,
                    max_uncompressed_bytes=DEFAULT_MAX_UNCOMPRESSED_BYTES,
                    max_members=DEFAULT_MAX_MEMBERS,
                )
        # zipfile and its decompressors raise many unrelated types for a damaged or
        # unsupported archive (RuntimeError for an encrypted member, OSError, ...).
        except Exception as exc:
            raise ScittError(f"{path} is not a verifiable Evidence Bundle: {exc}") from exc
    if outcome.unreadable:
        # An encrypted or damaged member is not a changed one: say it could not be read.
        raise ScittError(
            f"{path} is not a verifiable Evidence Bundle: cannot read member(s) "
            + ", ".join(outcome.unreadable[:5])
        )
    if not outcome.ok:
        raise ScittError(
            "the Evidence Bundle does not verify: " + "; ".join(outcome.problems()[:5])
        )
    return digest, outcome


def _reference_payload(digest: str, outcome: BundleVerification) -> dict[str, Any]:
    """What a statement says about one verified bundle: built here, compared on verify.

    Released versions signed exactly these derivations, so changing one would stop
    their statements verifying against their own bundles.
    """
    manifest = outcome.manifest
    raw = manifest.get("subject")
    subjects = [
        {"run_id": s.get("run_id"), "capsule_hash": s.get("capsule_hash")}
        for s in (raw if isinstance(raw, list) else [raw])
        if isinstance(s, dict)
    ]
    return {
        "type": STATEMENT_TYPE,
        "bundle_id": manifest.get("bundle_id"),
        "bundle_sha256": digest,
        "manifest_hash": manifest.get("manifest_hash"),
        "subjects": subjects,
        "bundle_signer_fingerprints": sorted(set(outcome.signatures.signer_fingerprints)),
        "bundle_members_signed": outcome.members_signed,
    }


def _sig_structure(protected: bytes, payload: bytes) -> bytes:
    return _cbor.encode(["Signature1", protected, b"", payload])


def sign_evidence_bundle(
    bundle_path: Path,
    signer: Any,
    *,
    issuer: str,
    subject: str | None = None,
    algorithm: int = ALG_ED25519,
) -> bytes:
    """Return a COSE_Sign1 Signed Statement referring to *bundle_path*.

    *signer* exposes ``sign(bytes) -> bytes`` and ``keyid: str`` and holds an
    Ed25519 key (:class:`~novafabric.evidence.signing.LocalSigner`). *issuer* is
    a self-asserted CWT ``iss`` claim; *subject* (CWT ``sub``) defaults to the
    bundle's URN. The bundle must pass its own verification recipe first.

    Raises:
        ScittError: an issuer or subject that is empty or not valid UTF-8, an
            unsupported algorithm, a bundle that cannot be read or does not
            verify, or a statement too large to be verified.
    """
    if not issuer:
        raise ScittError("issuer must not be empty")
    if subject == "":
        raise ScittError("subject must not be empty")
    if algorithm not in (ALG_ED25519, ALG_EDDSA):
        raise ScittError(f"unsupported COSE algorithm {algorithm}")
    reference = _reference_payload(*_check_bundle(Path(bundle_path)))
    sub = subject or f"urn:novafabric:evidence-bundle:{reference['bundle_id']}"
    try:
        protected = _cbor.encode(
            {
                _ALG: algorithm,
                _CTY: CONTENT_TYPE,
                _KID: str(signer.keyid).encode("utf-8"),
                _CWT_CLAIMS: {_ISS: issuer, _SUB: sub},
            }
        )
    except UnicodeEncodeError as exc:
        raise ScittError("issuer and subject must be valid UTF-8 text") from exc
    payload = json.dumps(reference, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = signer.sign(_sig_structure(protected, payload))
    statement = _cbor.encode(_cbor.Tag(_COSE_SIGN1_TAG, [protected, {}, payload, signature]))
    if len(statement) > MAX_STATEMENT_BYTES:
        raise ScittError(f"the statement would be larger than {MAX_STATEMENT_BYTES} bytes")
    return statement


def _parse(statement: bytes) -> tuple[bytes, dict[Any, Any], bytes, bytes]:
    if len(statement) > MAX_STATEMENT_BYTES:
        raise ScittError(f"the statement is larger than {MAX_STATEMENT_BYTES} bytes")
    try:
        item = _cbor.decode(statement)
    except _cbor.CborError as exc:
        raise ScittError(f"not a COSE_Sign1 message: {exc}") from exc
    if not isinstance(item, _cbor.Tag) or item.number != _COSE_SIGN1_TAG:
        raise ScittError("not a tagged COSE_Sign1 message")
    parts = item.value
    if not isinstance(parts, list) or len(parts) != 4:
        raise ScittError("COSE_Sign1 must have four elements")
    protected, unprotected, payload, signature = parts
    if not (isinstance(protected, bytes) and isinstance(unprotected, dict)):
        raise ScittError("malformed COSE_Sign1 headers")
    if payload is None:
        raise ScittError("detached payloads are not supported")
    if not (isinstance(payload, bytes) and isinstance(signature, bytes)):
        raise ScittError("malformed COSE_Sign1 payload or signature")
    return protected, unprotected, payload, signature


def verify_signed_statement(
    statement: bytes, *, public_pem: bytes, bundle_path: Path | None = None
) -> StatementVerification:
    """Verify a Signed Statement offline against a key the caller trusts.

    *public_pem* is required: the statement carries only a key identifier, and a
    signature is meaningful only under a key obtained out of band. With
    *bundle_path* the bundle must pass its own verification recipe, and its file
    digest, manifest hash, id, subjects, signer fingerprints and members-signed
    flag must equal the signed ones.

    Raises:
        ScittError: on any failed check.
    """
    protected, unprotected, payload, signature = _parse(statement)
    try:
        header = _cbor.decode(protected)
    except _cbor.CborError as exc:
        raise ScittError(f"malformed protected header: {exc}") from exc
    if not isinstance(header, dict):
        raise ScittError("the protected header is not a map")
    if header.get(_ALG) not in (ALG_ED25519, ALG_EDDSA):
        raise ScittError(f"unsupported COSE algorithm {header.get(_ALG)!r}")
    # When present, ``crit`` holds at least one label (RFC 9052 section 3.1). An array
    # entry may be any CBOR item: a list is unhashable, and ``True`` equals 1.
    critical = header.get(_CRIT)
    if _CRIT in header and (
        not isinstance(critical, list)
        or not critical
        or any(type(label) is not int or label not in _UNDERSTOOD for label in critical)
    ):
        raise ScittError("the statement marks a header parameter critical that is not understood")
    claims = header.get(_CWT_CLAIMS)
    if not isinstance(claims, dict):
        raise ScittError("the CWT Claims header (15) is missing")
    issuer, subject = claims.get(_ISS), claims.get(_SUB)
    if not (isinstance(issuer, str) and issuer and isinstance(subject, str) and subject):
        raise ScittError("CWT Claims must carry text iss and sub")
    key_id = header.get(_KID)
    if not isinstance(key_id, bytes):
        raise ScittError("the kid header (4) is missing")
    try:
        valid = verify_with_pem(public_pem, _sig_structure(protected, payload), signature)
    except ValueError as exc:
        raise ScittError(f"unusable public key: {exc}") from exc
    if not valid:
        raise ScittError("signature verification failed")
    if header.get(_CTY) != CONTENT_TYPE:
        raise ScittError(f"unexpected content type {header.get(_CTY)!r}")
    try:
        reference = json.loads(payload)
    except (ValueError, RecursionError) as exc:  # deep nesting is not a ValueError
        raise ScittError("the payload is not JSON") from without_document(exc)
    if not isinstance(reference, dict) or reference.get("type") not in (
        STATEMENT_TYPE,
        EARLIER_STATEMENT_TYPE,
    ):
        raise ScittError("the payload is not an Evidence Bundle reference")
    if bundle_path is not None:
        actual = _reference_payload(*_check_bundle(Path(bundle_path)))
        if actual["bundle_sha256"] != reference.get("bundle_sha256"):
            raise ScittError("the Evidence Bundle is not the one the statement signs")
        if actual["manifest_hash"] != reference.get("manifest_hash"):
            raise ScittError("the bundle manifest hash differs from the signed one")
        for field in (
            "bundle_id",
            "subjects",
            "bundle_signer_fingerprints",
            "bundle_members_signed",
        ):
            # Compared as JSON text: ``1 == True`` in Python. A missing field differs.
            if field not in reference or json.dumps(reference[field], sort_keys=True) != (
                json.dumps(actual[field], sort_keys=True)
            ):
                raise ScittError(f"the signed {field} differs from what the bundle holds")
    receipts = unprotected.get(_RECEIPTS, [])
    return StatementVerification(
        issuer=issuer,
        subject=subject,
        key_id=key_id,
        payload=reference,
        bundle_checked=bundle_path is not None,
        unverified_receipts=len(receipts) if isinstance(receipts, list) else 0,
    )
