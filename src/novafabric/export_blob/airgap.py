"""Air-gap bundle format: build + verify fully offline (ADR-0249 slice 1).

One tar artifact whose members are inventoried in a DSSE-signed
``airgap-manifest.json`` — the same single-DSSE-writer stack every other
NovaFabric attestation uses (``evidence/intoto.py``), not a second signing
path. Verification needs **zero network**: the public key, the manifest, and
the bytes travel together.

Slice 1 is the *format/verifier* half (the repo's standing slice rule).
``scripts/build_airgap_bundle.py --closure-wheel`` adds the Python wheelhouse
closure on top of it, and ``scripts/verify_airgap_bundle.py`` is a
standard-library re-implementation of :func:`verify_bundle` that runs before
anything is installed (a test pins the two to the same format). The builder
also bundles the Helm chart, the image for the wheelhouse's own CPU architecture
(one bundle per architecture), the docs site and an advisory snapshot (ADR-0249 D4).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import tarfile
import time
import zlib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from novafabric._bounded_read import read_regular_bytes
from novafabric._bounded_tar import bounded_tarinfo

MANIFEST_NAME = "airgap-manifest.json"
ENVELOPE_NAME = "airgap-manifest.dsse.json"
PAYLOAD_TYPE = "application/vnd.novafabric.airgap-manifest+json"
SCHEMA_VERSION = "0.1.0"

_ONE_PUBLIC_KEY = re.compile(
    rb"\s*-----BEGIN PUBLIC KEY-----\r?\n([A-Za-z0-9+/=\s]+)-----END PUBLIC KEY-----\s*"
)
_ED25519_DER_PREFIX = bytes.fromhex("302a300506032b6570032100")  # 32 key bytes follow


class AirgapBundleError(Exception):
    """Building or verifying an air-gap bundle failed; the message says where."""


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    members_verified: int
    errors: list[str]
    #: The fingerprint of the given key; None when the key was refused.
    public_key_sha256: str | None = None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


#: Largest member parsed as a key file; bigger ones are still searched for the key's bytes.
_KEY_PARSE_LIMIT = 1 << 20

_SCAN_CHUNK = 1 << 20

#: Largest manifest or envelope read into memory during verification.
_SMALL_MEMBER_LIMIT = 64 << 20


def unsafe_name_reason(name: str) -> str | None:
    """Why *name* may not be a bundle member path, or ``None`` if it may.

    The same rule as ``scripts/verify_airgap_bundle.py``: the bundle is
    extracted under a root, so a member path is relative, has no ``..``,
    ``.`` or empty component, and holds no NUL or backslash.
    """
    if not name or "\x00" in name or "\\" in name:
        return "empty, NUL or backslash in the name"
    if name.startswith("/"):
        return "absolute path"
    if any(part in ("..", ".", "") for part in name.split("/")):
        return "'..', '.' or empty path component"
    return None


def _read_small(tar: tarfile.TarFile, info: tarfile.TarInfo) -> bytes:
    if info.size > _SMALL_MEMBER_LIMIT:
        raise ValueError(f"{info.name!r} is {info.size} bytes, over the limit")
    fobj = tar.extractfile(info)
    if fobj is None:
        raise ValueError(f"{info.name!r} is not a regular file")
    return fobj.read()


def _signing_key_material(signing_key: Path) -> tuple[tuple[bytes, bytes], bytes]:
    """((raw 32-byte seed, PKCS#8 PEM body), raw public key) of the key at *signing_key*."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = serialization.load_pem_private_key(read_regular_bytes(signing_key), password=None)
    if not isinstance(key, Ed25519PrivateKey):  # LocalSigner already refused this
        raise AirgapBundleError(f"{signing_key} is not an ed25519 private key")
    der = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    needles = (key.private_bytes_raw(), base64.b64encode(der))
    return needles, key.public_key().public_bytes_raw()


def _contains_any(src: Path, needles: tuple[bytes, ...]) -> bool:
    """Whether any needle occurs in *src*, read in chunks that overlap by a needle."""
    overlap = max(len(n) for n in needles) - 1
    tail = b""
    with src.open("rb") as f:
        for chunk in iter(lambda: f.read(_SCAN_CHUNK), b""):
            window = tail + chunk
            if any(n in window for n in needles):
                return True
            tail = window[-overlap:]
    return False


def _holds_key(src: Path, needles: tuple[bytes, ...], public_raw: bytes) -> bool:
    """True when *src* carries the signing key in any encoding we can read.

    Catches the raw seed (raw, PKCS#8 DER) and the PKCS#8 PEM body anywhere in
    a file of any size, and a PEM, DER or OpenSSH key file of up to
    :data:`_KEY_PARSE_LIMIT` bytes whose public half is the signing key's. A
    copy encrypted under a passphrase, or packed inside a compressed archive,
    is not caught.
    """
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if _contains_any(src, needles):
        return True
    if src.stat().st_size > _KEY_PARSE_LIMIT:
        return False
    data = src.read_bytes()
    loaders = (
        serialization.load_pem_private_key,
        serialization.load_der_private_key,
        serialization.load_ssh_private_key,
    )
    for loader in loaders:
        try:
            key = loader(data, None)
        except (ValueError, TypeError, UnsupportedAlgorithm):
            continue
        if (
            isinstance(key, Ed25519PrivateKey)
            and key.public_key().public_bytes_raw() == public_raw
        ):
            return True
    return False


def build_bundle(
    out_path: Path,
    members: dict[str, Path],
    *,
    signing_key: Path,
    nova_version: str,
    created_at: float | None = None,
) -> Path:
    """Write ``out_path`` (tar) containing *members* + the signed manifest.

    ``members`` maps the in-bundle path → source file. The manifest inventories
    every member with its SHA-256 and size; the DSSE envelope over the
    manifest is signed with the ed25519 key at *signing_key* (the
    ``evidence/signing.LocalSigner`` format). Unsigned bundles are not a
    thing — a bundle that cannot be verified offline defeats its purpose.
    """
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    check_export_target(out_path)
    from novafabric.evidence.intoto import dsse_sign_payload
    from novafabric.evidence.signing import LocalSigner

    if not members:
        raise AirgapBundleError("refusing to build an empty bundle")
    signer = LocalSigner(signing_key)
    needles, public_raw = _signing_key_material(signing_key)
    for arcname, src in members.items():
        # A link would be stored as a link entry naming a path on this host,
        # which the offline verifier refuses: never sign a bundle it rejects.
        if src.is_symlink() or not src.is_file():
            raise AirgapBundleError(
                f"member {arcname!r}: source {src} is not a regular file (links are refused)"
            )
        reason = unsafe_name_reason(arcname)
        if reason:
            raise AirgapBundleError(f"member name {arcname!r} is unsafe ({reason})")
        if arcname in (MANIFEST_NAME, ENVELOPE_NAME):
            raise AirgapBundleError(f"member name {arcname!r} is reserved")
        # The signing secret must never travel with the bundle it signs: not the
        # key file itself, and not the same key under another name or encoding.
        if src.resolve() == signing_key.resolve() or _holds_key(src, needles, public_raw):
            raise AirgapBundleError(
                f"member {arcname!r} is the signing key; it must never enter the bundle"
            )

    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "novafabric-airgap-bundle",
        "nova_version": nova_version,
        "created_at": created_at if created_at is not None else time.time(),
        "members": [
            {
                "path": arcname,
                "sha256": _sha256_file(src),
                "size": src.stat().st_size,
            }
            for arcname, src in sorted(members.items())
        ],
    }
    manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode()
    envelope = dsse_sign_payload(manifest_bytes, PAYLOAD_TYPE, signer)
    envelope_bytes = json.dumps(envelope, indent=2, sort_keys=True).encode()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out_path, "w") as tar:
        for arcname, src in sorted(members.items()):
            tar.add(src, arcname=arcname, recursive=False)
        for name, blob in ((MANIFEST_NAME, manifest_bytes), (ENVELOPE_NAME, envelope_bytes)):
            info = tarfile.TarInfo(name)
            info.size = len(blob)
            info.mtime = int(manifest["created_at"])
            import io

            tar.addfile(info, io.BytesIO(blob))
    return out_path


def _has_trailing_data(tar: tarfile.TarFile) -> bool:
    """Whether anything but zero padding follows the last entry *tar* listed.

    ``tarfile`` stops, without an error, at the end-of-archive marker or at a
    header it cannot read. Bytes after that point are in no manifest, yet
    another tool (``tar --ignore-zeros``) would extract them.
    """
    fobj = tar.fileobj
    assert fobj is not None
    fobj.seek(tar.offset)
    return any(c.count(0) != len(c) for c in iter(lambda: fobj.read(_SCAN_CHUNK), b""))


def _trailing_data_error(bundle: Path, names: list[str]) -> str:
    last = repr(names[-1]) if names else "none"
    return (
        f"{bundle.name!r} has data after its last readable entry ({last}): hidden or "
        "damaged entries are not covered by the signed manifest"
    )


def read_public_key(pem: bytes) -> tuple[bytes, str]:
    """The one ed25519 key in *pem*, written out anew, and the SHA-256 of its DER form.

    The digest is the fingerprint the air-gap guide has people compare, so the file may
    hold nothing but that key: what was compared is then what the signature is checked
    with, whichever program reads it. Raises ``ValueError`` for anything else.
    """
    found = _ONE_PUBLIC_KEY.fullmatch(pem)
    if found is None:
        raise ValueError("the file must hold one PUBLIC KEY block in PEM form and nothing else")
    try:
        der = base64.b64decode(b"".join(found[1].split()), validate=True)
    except ValueError:
        raise ValueError("the PUBLIC KEY block is not valid base64") from None
    if len(der) != len(_ED25519_DER_PREFIX) + 32 or not der.startswith(_ED25519_DER_PREFIX):
        raise ValueError("public key is not ed25519")
    body = base64.b64encode(der)
    clean = b"-----BEGIN PUBLIC KEY-----\n" + body + b"\n-----END PUBLIC KEY-----\n"
    return clean, hashlib.sha256(der).hexdigest()


def verify_bundle(bundle_path: Path, *, public_key_pem: bytes) -> VerifyResult:
    """Verify *bundle_path* fully offline; every failure is named, none is fatal
    to the report (an auditor wants the complete list, not the first hit).

    *public_key_pem* must be one ed25519 public key and nothing else. The result has
    the fingerprint of that key (:func:`read_public_key`)."""
    try:
        clean, fingerprint = read_public_key(public_key_pem)
    except ValueError as exc:
        return VerifyResult(False, 0, [f"public key refused: {exc}"])
    return replace(_verify_with_key(bundle_path, clean), public_key_sha256=fingerprint)


def _verify_with_key(bundle_path: Path, public_key_pem: bytes) -> VerifyResult:
    from novafabric.evidence.intoto import dsse_verify
    from novafabric.evidence.signing import verify_with_pem

    errors: list[str] = []
    verified = 0
    # The headers are read before the signature can be checked, so they are bounded.
    unreadable = (OSError, tarfile.TarError, EOFError, zlib.error)
    try:
        tar = tarfile.open(bundle_path, "r", tarinfo=bounded_tarinfo())
    except unreadable as exc:
        return VerifyResult(False, 0, [f"bundle is not a readable tar: {exc}"])
    with tar:
        # The same structural rules as scripts/verify_airgap_bundle.py: a link
        # entry is read through to whatever it names (or crashes the read), and
        # a repeated name hides which bytes an extraction keeps.
        try:
            infos = tar.getmembers()
        except unreadable as exc:
            return VerifyResult(False, 0, [f"bundle is not a readable tar: {exc}"])
        by_name: dict[str, tarfile.TarInfo] = {}
        for info in infos:
            if info.name in by_name:
                errors.append(f"member {info.name!r} appears more than once in the tar")
            by_name[info.name] = info
            if not info.isfile():
                errors.append(
                    f"member {info.name!r} is not a regular file "
                    "(links, devices and directories are refused)"
                )
        try:
            if _has_trailing_data(tar):
                errors.append(_trailing_data_error(bundle_path, list(by_name)))
        except unreadable as exc:
            errors.append(f"cannot read to the end of {bundle_path.name!r}: {exc}")
        for required in (MANIFEST_NAME, ENVELOPE_NAME):
            if required not in by_name:
                errors.append(f"bundle is missing {required}")
        if errors:
            return VerifyResult(False, 0, errors)

        try:
            manifest_bytes = _read_small(tar, by_name[MANIFEST_NAME])
            envelope = json.loads(_read_small(tar, by_name[ENVELOPE_NAME]))
            if not isinstance(envelope, dict):
                raise ValueError("the envelope is not a JSON object")
            signed_payload = base64.b64decode(envelope["payload"], validate=True)
        except (ValueError, KeyError, TypeError) as exc:
            return VerifyResult(False, 0, [f"signature envelope is malformed: {exc}"])
        payload_type = envelope.get("payloadType")
        if payload_type != PAYLOAD_TYPE:
            return VerifyResult(
                False,
                0,
                [f"envelope payloadType is {payload_type!r}, expected {PAYLOAD_TYPE!r}"],
            )

        # 1. Signature over the manifest, offline (ed25519 PEM helper from
        # the evidence stack; byte-exact payload comparison, not dict-equal).
        try:
            dsse_verify(
                envelope,
                lambda pae, sig: verify_with_pem(public_key_pem, pae, sig),
            )
        except Exception as exc:  # noqa: BLE001 — reported, not raised
            return VerifyResult(False, 0, [f"manifest signature invalid: {exc}"])
        if signed_payload != manifest_bytes:
            return VerifyResult(
                False, 0, ["manifest bytes do not match the signed payload"]
            )

        try:
            manifest = json.loads(manifest_bytes)
        except ValueError as exc:
            return VerifyResult(False, 0, [f"manifest is not valid JSON: {exc}"])
        shape = _manifest_shape_errors(manifest)
        if shape:
            return VerifyResult(False, 0, shape)

        # 2. Every inventoried member present and hash-exact; every extra
        # member named (an unsigned stowaway is a finding, not a shrug).
        inventoried = {m["path"] for m in manifest["members"]}
        extras = set(by_name) - inventoried - {MANIFEST_NAME, ENVELOPE_NAME}
        for extra in sorted(extras):
            errors.append(f"member {extra!r} is present but not in the signed manifest")
        for member in manifest["members"]:
            path = member["path"]
            entry = by_name.get(path)
            fobj = tar.extractfile(entry) if entry is not None else None
            if entry is None or fobj is None:
                errors.append(f"member {path!r} is in the manifest but missing")
                continue
            if entry.size != member["size"]:
                errors.append(
                    f"member {path!r} size mismatch: manifest {member['size']}, "
                    f"actual {entry.size}"
                )
                continue
            h = hashlib.sha256()
            for chunk in iter(lambda: fobj.read(1 << 20), b""):  # an image member is ~1 GiB
                h.update(chunk)
            digest = h.hexdigest()
            if digest != member["sha256"]:
                errors.append(
                    f"member {path!r} hash mismatch: manifest {member['sha256'][:12]}…, "
                    f"actual {digest[:12]}…"
                )
                continue
            verified += 1

    return VerifyResult(not errors, verified, errors)


def _manifest_shape_errors(manifest: Any) -> list[str]:
    """Problems with a signed manifest's shape; ``[]`` when every member is usable."""
    if not isinstance(manifest, dict):
        return ["manifest is not a JSON object"]
    members = manifest.get("members")
    if not isinstance(members, list) or not members:
        return ["manifest lists no members"]
    errors: list[str] = []
    seen: set[str] = set()
    for index, member in enumerate(members):
        if not isinstance(member, dict) or not isinstance(member.get("path"), str):
            errors.append(f"manifest member #{index} has no path")
            continue
        path = member["path"]
        reason = unsafe_name_reason(path)
        if reason:
            errors.append(f"manifest member {path!r} has an unsafe path ({reason})")
        if path in (MANIFEST_NAME, ENVELOPE_NAME):
            errors.append(f"manifest member {path!r} uses a reserved name")
        if path in seen:
            errors.append(f"manifest lists {path!r} twice")
        seen.add(path)
        digest = member.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            errors.append(f"manifest member {path!r} has no valid sha256")
        size = member.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            errors.append(f"manifest member {path!r} has no valid size")
    return errors
