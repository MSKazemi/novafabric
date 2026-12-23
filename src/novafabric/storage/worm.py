from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable
from typing import Literal, Protocol, runtime_checkable

from pydantic import AwareDatetime, BaseModel

#: Object metadata key the cloud adapters store the content's sha256 hex digest under.
SHA256_METADATA_KEY = "sha256"

class WormContentMismatchError(Exception):
    """The stored bytes no longer match the digest recorded when they were put."""

    def __init__(self, capsule_id: str) -> None:
        super().__init__(f"{capsule_id!r}: stored content does not match its recorded sha256")
        self.capsule_id = capsule_id


class WormContentConflictError(Exception):
    """A put under an existing id with other bytes. The stored object is unchanged."""

    def __init__(self, capsule_id: str) -> None:
        super().__init__(f"{capsule_id!r} is already stored with different content")
        self.capsule_id = capsule_id


#: Read size when a cloud adapter stream-hashes an object (memory stays bounded).
HASH_CHUNK_BYTES = 1024 * 1024

#: ``IntegrityResult.status`` values. Only ``ok`` means the content was checked
#: and matched; ``unverified`` means there was nothing to check it against.
IntegrityStatus = Literal["ok", "unverified", "mismatch", "missing", "error"]


class WormReceipt(BaseModel):
    capsule_id: str
    backend_type: str          # "s3" | "azure" | "gcs" | "local"
    #: ``None`` when the backend reports no retention date: the object is not locked.
    locked_until: AwareDatetime | None
    backend_confirmation_token: str   # S3 ETag, Azure versionId, GCS generation, or local row-id


class WormEntry(BaseModel):
    capsule_id: str
    #: ``None`` when the backend's listing does not report a per-object retention
    #: date (Azure and GCS: a container/bucket-level policy). Unknown, never guessed.
    locked_until: AwareDatetime | None
    size_bytes: int


class IntegrityResult(BaseModel):
    capsule_id: str
    ok: bool
    error: str = ""
    #: What the check established (additive; ``None`` from adapters that do not set
    #: it). ``ok`` is True only for ``status == "ok"``.
    status: IntegrityStatus | None = None


def unverified_result(capsule_id: str) -> IntegrityResult:
    """No stored digest to compare: present, but its content was not checked."""
    return IntegrityResult(
        capsule_id=capsule_id,
        ok=False,
        status="unverified",
        error=f"unverified: no {SHA256_METADATA_KEY} metadata stored with the object",
    )


def sha256_of_chunks(chunks: Iterable[bytes]) -> str:
    """Hex sha256 of *chunks*, hashed as they arrive (no whole-object buffer)."""
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(chunk)
    return digest.hexdigest()


def compare_digest_result(capsule_id: str, stored: str, actual: str) -> IntegrityResult:
    """``ok`` only when the stored sha256 metadata equals the content's digest."""
    # Bytes, so a non-ASCII metadata value is a mismatch rather than a TypeError.
    if hmac.compare_digest(stored.strip().lower().encode(), actual.encode()):
        return IntegrityResult(capsule_id=capsule_id, ok=True, status="ok")
    return IntegrityResult(
        capsule_id=capsule_id,
        ok=False,
        status="mismatch",
        error="sha256 mismatch: the stored metadata does not match the content",
    )


@runtime_checkable
class WormAdapter(Protocol):
    def put(self, capsule_id: str, data: bytes, retention_days: int) -> WormReceipt: ...
    def get(self, capsule_id: str) -> bytes: ...
    def lock(self, capsule_id: str, hold_id: str) -> None: ...
    def list(self, prefix: str | None = None) -> list[WormEntry]: ...
    def verify_integrity(self, capsule_id: str) -> IntegrityResult: ...
