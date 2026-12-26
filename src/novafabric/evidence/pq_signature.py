"""Opt-in ML-DSA-65 (FIPS 204) countersignature over a finished Evidence Bundle.

The signature is a DSSE envelope in a file *beside* the ZIP (``<bundle>.mldsa.json``)
that signs the ZIP's SHA-256. The bundle, its ed25519 attestations and any
cosign/Sigstore check of them are unchanged, and a reader that knows nothing about
the file loses nothing it had. The price: the file can be left behind or deleted, so
only a verifier that *requires* it (``nova verify --pq-public-key``) learns it is gone.

``cryptography`` is imported lazily: a release or backend without ML-DSA must report
that it cannot sign or check, never skip the check and pass.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization

from novafabric._decode_error import without_document
from novafabric._safe_path import atomic_write_bytes
from novafabric.evidence.intoto import dsse_sign_payload, dsse_verify
from novafabric.evidence.selection import _unique_keys

ALGORITHM = "ML-DSA-65"
SIDECAR_SUFFIX = ".mldsa.json"
PAYLOAD_TYPE = "application/vnd.novafabric.bundle-pq+json"
# The signature is 3309 bytes, so a real file is under 5 KiB.
_MAX_SIDECAR_BYTES = 64 * 1024
_MAX_KEY_BYTES = 64 * 1024


class PqSignatureError(Exception):
    """A post-quantum signature could not be made or checked."""


class PqUnavailableError(PqSignatureError):
    """The installed ``cryptography`` or its backend has no ML-DSA."""

    def __init__(self) -> None:
        super().__init__(f"this installation of 'cryptography' does not support {ALGORITHM}")


@dataclass(frozen=True)
class PqCheck:
    status: Literal["verified", "failed"]
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "verified"


def sidecar_path(bundle_path: Path) -> Path:
    return bundle_path.with_name(bundle_path.name + SIDECAR_SUFFIX)


def _mldsa() -> Any:
    try:
        from cryptography.hazmat.primitives.asymmetric import mldsa  # noqa: PLC0415
    except ImportError as exc:
        raise PqUnavailableError() from exc
    return mldsa


def _read_bounded(path: Path, limit: int) -> bytes:
    if not path.is_file():
        raise PqSignatureError(f"{path.name}: not a regular file, or missing")
    with path.open("rb") as fh:
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise PqSignatureError(f"{path.name}: larger than {limit} bytes")
    return data


def _key_id(public_key: Any) -> str:
    pem = public_key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return "sha256:" + hashlib.sha256(pem).hexdigest()


class PqSigner:
    """An ML-DSA-65 private key, in the shape ``dsse_sign_payload`` takes."""

    def __init__(self, private_key_path: Path) -> None:
        mldsa = _mldsa()
        data = _read_bounded(private_key_path, _MAX_KEY_BYTES)
        try:
            key = serialization.load_pem_private_key(data, password=None)
        except UnsupportedAlgorithm as exc:
            raise PqUnavailableError() from exc
        except (TypeError, ValueError) as exc:
            raise PqSignatureError(
                f"{private_key_path.name}: not an unencrypted {ALGORITHM} private key in PEM"
            ) from exc
        if not isinstance(key, mldsa.MLDSA65PrivateKey):
            raise PqSignatureError(f"{private_key_path.name}: not an {ALGORITHM} private key")
        self._key = key
        self.keyid = _key_id(key.public_key())

    def sign(self, data: bytes) -> bytes:
        signature: bytes = self._key.sign(data)
        return signature


def _sha256_of(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def sign_bundle(bundle_path: Path, signer: PqSigner) -> Path:
    """Write the sidecar for *bundle_path*, which must not change afterwards."""
    payload = json.dumps(
        {"algorithm": ALGORITHM, "bundle_sha256": _sha256_of(bundle_path)},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    envelope = dsse_sign_payload(payload, PAYLOAD_TYPE, signer)
    return atomic_write_bytes(
        sidecar_path(bundle_path), json.dumps(envelope, indent=2).encode() + b"\n"
    )


def verify_bundle_pq(bundle_path: Path, public_key_path: Path) -> PqCheck:
    """Check the sidecar of *bundle_path* under the given key. Never passes by default."""
    try:
        mldsa = _mldsa()
        try:
            key = serialization.load_pem_public_key(
                _read_bounded(public_key_path, _MAX_KEY_BYTES)
            )
        except UnsupportedAlgorithm as exc:
            raise PqUnavailableError() from exc
        except ValueError as exc:
            raise PqSignatureError(f"{public_key_path.name}: not a PEM public key") from exc
        if not isinstance(key, mldsa.MLDSA65PublicKey):
            raise PqSignatureError(f"{public_key_path.name}: not an {ALGORITHM} public key")

        sidecar = sidecar_path(bundle_path)
        if not sidecar.exists():
            raise PqSignatureError(f"no {ALGORITHM} signature: {sidecar.name} is missing")
        raw = _read_bounded(sidecar, _MAX_SIDECAR_BYTES)

        def check(pae: bytes, signature: bytes) -> bool:
            try:
                key.verify(signature, pae)
            except InvalidSignature:
                return False
            return True

        try:
            envelope = json.loads(raw, object_pairs_hook=_unique_keys)
            if envelope["payloadType"] != PAYLOAD_TYPE:
                raise PqSignatureError(f"{sidecar.name}: wrong payloadType")
            base64.b64decode(envelope["signatures"][0]["sig"], validate=True)
            signed = dsse_verify(envelope, check)
            algorithm, digest = signed["algorithm"], signed["bundle_sha256"]
        except (ValueError, KeyError, IndexError, TypeError, RecursionError) as exc:
            raise PqSignatureError(
                f"{sidecar.name}: signature does not verify under this key, or the file "
                "is malformed"
            ) from without_document(exc)
        if algorithm != ALGORITHM:
            raise PqSignatureError(f"{sidecar.name}: signed for another algorithm")
        if digest != _sha256_of(bundle_path):
            raise PqSignatureError("the signature is over a different bundle than this one")
    except (PqSignatureError, OSError) as exc:
        return PqCheck("failed", str(exc))
    return PqCheck("verified")
