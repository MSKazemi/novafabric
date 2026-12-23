from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any

from .worm import (
    SHA256_METADATA_KEY,
    IntegrityResult,
    WormContentConflictError,
    WormContentMismatchError,
    WormEntry,
    WormReceipt,
    compare_digest_result,
    unverified_result,
)


class GCSWormAdapter:
    """Google Cloud Storage Bucket Lock WORM adapter.

    Requires the bucket to have a retention policy (retentionPolicy) configured.
    google-cloud-storage must be installed: pip install novafabric[worm-gcs]
    """

    def __init__(self, bucket: Any) -> None:
        # bucket: google.cloud.storage.Bucket
        self._bucket = bucket

    def put(self, capsule_id: str, data: bytes, retention_days: int) -> WormReceipt:
        locked_until = datetime.now(tz=timezone.utc) + timedelta(days=retention_days)
        blob = self._bucket.blob(capsule_id)
        # verify_integrity compares the content against this digest.
        blob.metadata = {SHA256_METADATA_KEY: hashlib.sha256(data).hexdigest()}
        # An upload altered on the way is refused, so no receipt is issued for it.
        # Create-only: a bucket without a retention policy would otherwise replace the object.
        try:
            blob.upload_from_string(data, checksum="crc32c", if_generation_match=0)
        except Exception as exc:
            # google.api_core's PreconditionFailed, matched by code: the extra is optional.
            if getattr(exc, "code", None) != 412:
                raise
            existing = self._bucket.get_blob(capsule_id)
            if existing is None:
                raise
            if existing.download_as_bytes() != data:
                raise WormContentConflictError(capsule_id) from exc
            # Already stored: report its date, which this put did not extend.
            blob = existing
            locked_until = existing.retention_expiration_time or (
                existing.time_created + timedelta(days=retention_days)
            )
        return WormReceipt(
            capsule_id=capsule_id,
            backend_type="gcs",
            locked_until=locked_until,
            backend_confirmation_token=str(blob.generation or ""),
        )

    def get(self, capsule_id: str) -> bytes:
        # ``get_blob`` loads the metadata and pins the generation it describes;
        # for an absent object, ``blob`` lets the download raise the client's error.
        blob = self._bucket.get_blob(capsule_id) or self._bucket.blob(capsule_id)
        data: bytes = blob.download_as_bytes()
        # Objects stored without the digest (by an earlier version or another
        # writer) cannot be checked and are returned as they are.
        stored = (blob.metadata or {}).get(SHA256_METADATA_KEY)
        if stored:
            actual = hashlib.sha256(data).hexdigest()
            if not compare_digest_result(capsule_id, str(stored), actual).ok:
                raise WormContentMismatchError(capsule_id)
        return data

    def lock(self, capsule_id: str, hold_id: str) -> None:
        blob = self._bucket.blob(capsule_id)
        blob.temporary_hold = True
        blob.patch()

    def list(self, prefix: str | None = None) -> list[WormEntry]:
        blobs = list(self._bucket.list_blobs(prefix=prefix))
        return [
            WormEntry(
                capsule_id=b.name,
                # Unknown: GCS retention is a bucket-level policy and list_blobs
                # returns no per-blob retain-until date. Never invented.
                locked_until=None,
                size_bytes=b.size or 0,
            )
            for b in blobs
        ]

    def verify_integrity(self, capsule_id: str) -> IntegrityResult:
        """Stream-hash the blob and compare it with the sha256 ``put`` stored.

        ``ok`` only on a match. A blob stored without that metadata is
        ``unverified`` (its content was not checked), a different digest is a
        ``mismatch``, an absent blob is ``missing``, and a failed request is an
        ``error``: none of them is ok.
        """
        try:
            blob = self._bucket.get_blob(capsule_id)  # loads metadata, not content
            if blob is None:
                return IntegrityResult(
                    capsule_id=capsule_id, ok=False, status="missing", error="not found"
                )
            stored = (blob.metadata or {}).get(SHA256_METADATA_KEY)
            if not stored:
                return unverified_result(capsule_id)
            sink = _HashingSink()
            blob.download_to_file(sink)  # written in chunks, hashed as it arrives
            actual = sink.hexdigest()
        except Exception as exc:
            return IntegrityResult(
                capsule_id=capsule_id, ok=False, status="error", error=str(exc)
            )
        return compare_digest_result(capsule_id, str(stored), actual)


class _HashingSink:
    """A write-only file object that keeps only the running sha256 of what it receives."""

    def __init__(self) -> None:
        self._digest = hashlib.sha256()

    def write(self, chunk: bytes) -> int:
        self._digest.update(chunk)
        return len(chunk)

    def hexdigest(self) -> str:
        return self._digest.hexdigest()
