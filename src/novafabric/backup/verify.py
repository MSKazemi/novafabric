"""Offline verification of a backup set against its manifest (ADR-0181).

``verify_backup`` recomputes every member's SHA-256 against the manifest and,
when the set carries a DSSE envelope, verifies the manifest signature. It needs
no live deployment, no network, and no private keys. Per the spec, a single
member mismatch is a **verification failure of the whole set**, never a
warning; unknown manifest keys are rejected (closed schema); and a set found to
contain key material is an invalid set.

The DSSE envelope carries its own signing certificate, so a valid signature alone
shows only that the manifest is intact under *that* key. ADR-0331 makes a pinned
signer key the trust anchor: with ``signer_key`` (a ``sha256:`` SPKI fingerprint,
see :func:`resolve_signer_key`) the set passes only if one signature that verifies
on its own was made with the pinned key.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import tarfile
import zlib
from collections import Counter
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from pydantic import ValidationError

from novafabric._bounded_read import read_regular_bytes
from novafabric._capsule_fs import read_at_most
from novafabric._decode_error import without_document
from novafabric.backup._archive import (
    ManifestLimitError,
    check_manifest_values,
    load_manifest_json,
    manifest_limits,
    open_set,
)
from novafabric.backup.create import MANIFEST_DSSE_NAME, MANIFEST_NAME, is_denied
from novafabric.backup.models import BackupManifest, MemberCheck, VerifyResult
from novafabric.trust.novaseal.envelope import EnvelopeError, verify_envelope


class BackupVerifyError(Exception):
    """Raised when the archive or its manifest cannot be read at all."""


class SignerKeyError(ValueError):
    """Raised when a ``--signer-key`` value is neither a fingerprint nor a usable key file."""


#: Upper bound on a signer-key file. A PEM public key or certificate is a few KiB;
#: anything larger is not one, and reading it whole would be unbounded.
_MAX_SIGNER_KEY_BYTES = 1 << 20

_FINGERPRINT_PREFIX = "sha256:"

#: What reading a damaged ``.tar.gz`` can raise. ``tarfile`` wraps most damage in
#: ``TarError``, but a truncated gzip stream (an interrupted copy, a full disk)
#: raises ``EOFError``, corrupt deflate data can raise ``zlib.error``, and an
#: unreadable file raises ``OSError``. Each used to escape as a traceback from
#: ``nova backup verify`` and ``nova restore``.
_ARCHIVE_READ_ERRORS: tuple[type[BaseException], ...] = (
    tarfile.TarError,
    EOFError,
    zlib.error,
    OSError,
)


def verify_backup(path: Path, *, signer_key: str | None = None) -> VerifyResult:
    """Verify the backup set at *path* (a ``.tar.gz`` archive) offline.

    Returns a :class:`VerifyResult` listing ok / mismatched / missing members.
    ``ok`` is True only when every member hash matches, no normative-exclusion
    violation is found, and — for a signed set — the DSSE signature verifies.

    Args:
        path: The set's archive.
        signer_key: A pinned signer fingerprint (``sha256:<hex>`` over the DER
            SubjectPublicKeyInfo, as :func:`resolve_signer_key` returns it).
            When given, ``ok`` additionally requires a signature made with that
            key (ADR-0331); an unsigned set, an invalid signature or another
            signer is a failure. ``None`` keeps the integrity-only check.

    Raises:
        BackupVerifyError: when *path* is not a readable backup archive or its
            manifest is missing/malformed (including unknown manifest keys).
        SignerKeyError: *signer_key* is not a ``sha256:<64 hex>`` fingerprint.
    """
    # A malformed pin is the caller's error: refuse it before reading the set.
    pinned = _normalise_fingerprint(signer_key) if signer_key is not None else None

    if not path.exists():
        raise BackupVerifyError(f"Backup set not found: {path}")

    try:
        with open_set(path) as tar:
            manifest = _read_manifest(tar, path)
            errors: list[str] = []
            signers: list[str] = []
            checks = [_check_member(tar, m.path, m.sha256) for m in manifest.members]

            for member in manifest.members:
                # ADR-0216 D4: a key member is acceptable ONLY when the signed
                # manifest says includes_keys, the member is marked
                # key_material, and it sits under the reserved external/
                # prefixes. Anything else remains an invalid set.
                allow = (
                    manifest.includes_keys
                    and member.kind == "key_material"
                    and member.path.startswith("external/")
                )
                if is_denied(member.path, allow_keys=allow):
                    errors.append(
                        f"Set contains excluded path {member.path!r} — key material or "
                        "secrets must never appear in a backup set (invalid set)"
                    )

            errors.extend(_content_errors(tar, manifest))
            signature_verified = _verify_signature(
                tar, path, manifest, errors, signers
            )
    except _ARCHIVE_READ_ERRORS as exc:
        raise BackupVerifyError(f"Cannot read backup archive {path}: {exc}") from exc

    signer_pinned: bool | None = None
    if pinned is not None:
        signer_pinned = _check_pin(pinned, signature_verified, signers, errors)

    ok = (
        all(c.status == "ok" for c in checks)
        and not errors
        and signature_verified is not False
        and signer_pinned is not False
    )
    return VerifyResult(
        ok=ok,
        set_id=manifest.set_id,
        profile=manifest.profile,
        checks=checks,
        signing_status=manifest.signing_status,
        signature_verified=signature_verified,
        signer_fingerprints=signers,
        signer_pinned=signer_pinned,
        pinned_signer_fingerprint=pinned,
        errors=errors,
        includes_keys=manifest.includes_keys,
    )


def _content_errors(tar: tarfile.TarFile, manifest: BackupManifest) -> list[str]:
    """Why the archive and the member list do not describe the same set.

    Only listed members are hashed, so a set that lists none has nothing to
    verify, and any other entry (an added file, or a second one under a listed
    name) would pass unread. Directory entries carry no content.
    """
    errors: list[str] = []
    if not manifest.members:
        errors.append("Manifest lists no members: there is nothing to verify (invalid set)")
    expected = Counter([MANIFEST_NAME, MANIFEST_DSSE_NAME, *(m.path for m in manifest.members)])
    found = Counter(info.name for info in tar.getmembers() if not info.isdir())
    for name in sorted(found - expected):
        errors.append(
            f"Set holds an entry the manifest does not list, {name!r}: "
            "its bytes were never verified (invalid set)"
        )
    return errors


def resolve_signer_key(value: str) -> str:
    """Turn a ``--signer-key`` value into the ``sha256:`` SPKI fingerprint to pin.

    *value* is either a fingerprint as ``nova backup verify`` prints it
    (``sha256:`` + 64 hex digits) or the path of a PEM public key or PEM
    certificate. For a certificate only its SubjectPublicKeyInfo counts
    (ADR-0331 D4): a re-issued certificate for the same key gives the same
    fingerprint, and validity dates play no part.

    Raises:
        SignerKeyError: the value is a malformed fingerprint, or the file cannot
            be read or holds no PEM public key or certificate.
    """
    if value.startswith(_FINGERPRINT_PREFIX):
        return _normalise_fingerprint(value)

    key_path = Path(value).expanduser()
    try:
        data = read_regular_bytes(key_path)
    except OSError as exc:
        raise SignerKeyError(
            f"Cannot read signer key file {key_path}: {exc.strerror or exc}"
        ) from exc
    if len(data) > _MAX_SIGNER_KEY_BYTES:
        raise SignerKeyError(
            f"Signer key file {key_path} is larger than {_MAX_SIGNER_KEY_BYTES} bytes; "
            "expected a PEM public key or certificate"
        )
    try:
        if b"-----BEGIN CERTIFICATE-----" in data:
            der = x509.load_pem_x509_certificate(data).public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        else:
            der = serialization.load_pem_public_key(data).public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
    except (ValueError, TypeError) as exc:
        # The file's content is never echoed: a private key passed by mistake
        # must not end up in a terminal or a log.
        raise SignerKeyError(
            f"Signer key file {key_path} is not a PEM public key or PEM certificate"
        ) from exc
    return signer_fingerprint(der)


def _normalise_fingerprint(value: str) -> str:
    hex_part = value[len(_FINGERPRINT_PREFIX):] if value.startswith(_FINGERPRINT_PREFIX) else ""
    hex_part = hex_part.strip().lower()
    if len(hex_part) != 64 or any(ch not in "0123456789abcdef" for ch in hex_part):
        raise SignerKeyError(
            f"Signer key {value!r} is not a fingerprint of the form sha256:<64 hex digits>"
        )
    return _FINGERPRINT_PREFIX + hex_part


def _check_pin(
    pinned: str,
    signature_verified: bool | None,
    signers: list[str],
    errors: list[str],
) -> bool:
    """ADR-0331 D2: pass only if a verified signature was made with *pinned*."""
    if signature_verified is None:
        errors.append(
            f"Set is unsigned, so it cannot match the pinned signer key {pinned}"
        )
        return False
    if signature_verified is False:
        # The failed signature is already reported; say why the pin fails too.
        errors.append(f"No valid signature to compare with the pinned signer key {pinned}")
        return False
    if pinned in signers:
        return True
    errors.append(
        f"Signer key mismatch: the set is signed by "
        f"{', '.join(signers) or '(a key that could not be read)'}, "
        f"but the pinned signer key is {pinned}"
    )
    return False


def read_manifest(path: Path) -> BackupManifest:
    """Read and validate just the manifest of the set at *path* (no hashing).

    Restore uses this after :func:`verify_backup` to learn member roles,
    origins, and sensitivity — fields VerifyResult does not carry.
    """
    try:
        with open_set(path) as tar:
            return _read_manifest(tar, path)
    except _ARCHIVE_READ_ERRORS as exc:
        raise BackupVerifyError(f"Cannot read backup archive {path}: {exc}") from exc


def _read_manifest(tar: tarfile.TarFile, path: Path) -> BackupManifest:
    most, most_values = manifest_limits(path.stat().st_size)
    raw = _extract_bytes(tar, MANIFEST_NAME, most)
    if raw is None:
        raise BackupVerifyError(f"Backup set {path} has no {MANIFEST_NAME}")
    try:
        data = load_manifest_json(raw, most_values)
    except ManifestLimitError as exc:
        raise BackupVerifyError(str(exc)) from None
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        # json.loads on bytes raises UnicodeDecodeError, not JSONDecodeError,
        # for bytes that are not UTF-8; deeply nested arrays raise RecursionError.
        raise BackupVerifyError(
            f"{MANIFEST_NAME} is not valid UTF-8 JSON: {type(exc).__name__}: {exc}"
        ) from without_document(exc)
    try:
        # Closed schema: BackupManifest forbids unknown keys, per the spec.
        return BackupManifest.model_validate(data)
    except ValidationError as exc:
        raise BackupVerifyError(
            f"{MANIFEST_NAME} does not match the manifest schema: {exc}"
        ) from exc


def _check_member(tar: tarfile.TarFile, arc_path: str, expected_sha256: str) -> MemberCheck:
    digest = hashlib.sha256()
    try:
        fh = tar.extractfile(arc_path)
    except KeyError:
        fh = None
    if fh is None:
        return MemberCheck(path=arc_path, status="missing", expected_sha256=expected_sha256)
    with fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    status = "ok" if actual == expected_sha256 else "mismatch"
    return MemberCheck(
        path=arc_path,
        status=status,  # type: ignore[arg-type]
        expected_sha256=expected_sha256,
        actual_sha256=actual,
    )


def _verify_signature(
    tar: tarfile.TarFile,
    path: Path,
    manifest: BackupManifest,
    errors: list[str],
    signers: list[str],
) -> bool | None:
    """Verify the DSSE envelope when present. None means honestly unsigned.

    The envelope is checked under the key it carries; nothing here compares that
    key with the deployment's. On success *signers* receives the
    :func:`signer_fingerprint` of each signature that verifies on its own, so a
    reader (or the ADR-0331 pin) can.
    """
    # The envelope holds the manifest again, as base64: a third larger, plus signatures.
    most, most_values = manifest_limits(path.stat().st_size)
    dsse_bytes = _extract_bytes(tar, MANIFEST_DSSE_NAME, 2 * most)

    if manifest.signing_status == "unsigned":
        if dsse_bytes is not None:
            errors.append(
                f"Manifest says unsigned but the set contains {MANIFEST_DSSE_NAME}"
            )
            return False
        return None

    if dsse_bytes is None:
        errors.append(
            f"Manifest says signed but the set has no {MANIFEST_DSSE_NAME}"
        )
        return False

    try:
        check_manifest_values(dsse_bytes, most_values, MANIFEST_DSSE_NAME)
    except ValueError as exc:
        errors.append(str(exc))
        return False

    try:
        verify_envelope(dsse_bytes, expected_payload=manifest.signable_bytes())
    except EnvelopeError as exc:
        errors.append(f"Manifest DSSE signature verification failed: {exc}")
        return False
    signers.extend(_envelope_signers(dsse_bytes, manifest.signable_bytes()))
    return True


def signer_fingerprint(public_key_spki_der: bytes) -> str:
    """``sha256:<hex>`` over a DER SubjectPublicKeyInfo.

    The same value ``openssl x509 -in CERT -pubkey -noout | openssl pkey -pubin
    -outform DER | sha256sum`` prints for the signing certificate.
    """
    return f"sha256:{hashlib.sha256(public_key_spki_der).hexdigest()}"


def _b64(value: object) -> bytes:
    """Standard or URL-safe base64, padded or not — as the envelope verifier reads it."""
    if not isinstance(value, str):
        raise TypeError("not a base64 string")
    s = value.replace("-", "+").replace("_", "/")
    return base64.b64decode(s + "=" * (-len(s) % 4))


def _envelope_signers(dsse_bytes: bytes, expected_payload: bytes) -> list[str]:
    """Fingerprints of the keys whose signatures in the envelope verify.

    ``verify_envelope`` accepts an envelope when *any* signature verifies, so an
    envelope may also carry entries that do not: a valid signature under an
    attacker's key next to an entry that merely names the pinned key. Each entry
    is therefore checked on its own, and only one that verifies names a signer.
    """
    try:
        env = json.loads(dsse_bytes)
        sigs = env.get("signatures", [])
    except (ValueError, AttributeError):
        return []
    out: list[str] = []
    for sig in sigs if isinstance(sigs, list) else []:
        if not isinstance(sig, dict):
            continue
        try:
            verify_envelope(
                json.dumps({**env, "signatures": [sig]}).encode(),
                expected_payload=expected_payload,
            )
        except EnvelopeError:
            continue
        try:
            if sig.get("pubkey"):
                key = serialization.load_pem_public_key(_b64(sig["pubkey"]))
            elif sig.get("cert"):
                key = x509.load_der_x509_certificate(_b64(sig["cert"])).public_key()
            else:
                continue
            der = key.public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        except (ValueError, TypeError, binascii.Error):
            continue
        out.append(signer_fingerprint(der))
    return out


def _extract_bytes(tar: tarfile.TarFile, name: str, limit: int) -> bytes | None:
    try:
        size = tar.getmember(name).size
        fh = tar.extractfile(name)
    except KeyError:
        return None
    if fh is None:
        return None
    with fh:
        data = read_at_most(fh, size, limit)
    if len(data) > limit:
        raise BackupVerifyError(f"{name} is larger than {limit} bytes")
    return data
