from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any

from .worm import (
    HASH_CHUNK_BYTES,
    SHA256_METADATA_KEY,
    IntegrityResult,
    WormEntry,
    WormReceipt,
    compare_digest_result,
    sha256_of_chunks,
    unverified_result,
)


class WormListingIncompleteError(Exception):
    """An S3 listing could not be followed to its last page."""


class S3WormAdapter:
    """S3 Object Lock COMPLIANCE mode WORM adapter.

    Requires the bucket to have Object Lock enabled at creation time.
    boto3 must be installed: pip install novafabric[worm-s3]
    """

    def __init__(self, bucket: str, client: object | None = None) -> None:
        self._bucket = bucket
        if client is None:
            import boto3

            self._client: Any = boto3.client("s3")
        else:
            self._client = client

    def put(self, capsule_id: str, data: bytes, retention_days: int) -> WormReceipt:
        locked_until = datetime.now(tz=timezone.utc) + timedelta(days=retention_days)
        resp = self._client.put_object(
            Bucket=self._bucket,
            Key=capsule_id,
            Body=data,
            ObjectLockMode="COMPLIANCE",
            ObjectLockRetainUntilDate=locked_until,
            # verify_integrity compares the content against this digest.
            Metadata={SHA256_METADATA_KEY: hashlib.sha256(data).hexdigest()},
        )
        return WormReceipt(
            capsule_id=capsule_id,
            backend_type="s3",
            locked_until=locked_until,
            backend_confirmation_token=resp["ETag"],
        )

    def get(self, capsule_id: str) -> bytes:
        resp = self._client.get_object(Bucket=self._bucket, Key=capsule_id)
        return resp["Body"].read()  # type: ignore[no-any-return]

    def lock(self, capsule_id: str, hold_id: str) -> None:
        # S3 legal holds are boolean ON/OFF per object; hold_id is recorded for audit purposes only
        self._client.put_object_legal_hold(
            Bucket=self._bucket,
            Key=capsule_id,
            LegalHold={"Status": "ON"},
        )

    def list(self, prefix: str | None = None) -> list[WormEntry]:
        """Every object under *prefix*, across all ``ListObjectsV2`` pages.

        One call returns at most 1,000 keys; the rest were silently dropped before.

        Raises:
            WormListingIncompleteError: a page says it is truncated but gives no
                continuation token, or repeats one already followed.
        """
        kwargs: dict[str, Any] = {"Bucket": self._bucket}
        if prefix:
            kwargs["Prefix"] = prefix
        entries = []
        seen_tokens: set[str] = set()
        while True:
            resp = self._client.list_objects_v2(**kwargs)
            for obj in resp.get("Contents", []):
                lock_resp = self._client.get_object_retention(
                    Bucket=self._bucket, Key=obj["Key"]
                )
                entries.append(
                    WormEntry(
                        capsule_id=obj["Key"],
                        locked_until=lock_resp["Retention"]["RetainUntilDate"],
                        size_bytes=obj["Size"],
                    )
                )
            if not resp.get("IsTruncated"):
                return entries
            token = resp.get("NextContinuationToken")
            if not token or token in seen_tokens:
                raise WormListingIncompleteError(
                    f"bucket {self._bucket!r}: a truncated listing page "
                    f"{'repeated its' if token else 'gave no'} continuation token "
                    f"after {len(entries)} object(s)"
                )
            seen_tokens.add(token)
            kwargs["ContinuationToken"] = token

    def verify_integrity(self, capsule_id: str) -> IntegrityResult:
        """Stream-hash the object and compare it with the sha256 ``put`` stored.

        ``ok`` only on a match. An object stored without that metadata is
        ``unverified`` (its content was not checked), a different digest is a
        ``mismatch``, and a failed request is an ``error``: none of them is ok.
        """
        try:
            head = self._client.head_object(Bucket=self._bucket, Key=capsule_id)
            stored = (head.get("Metadata") or {}).get(SHA256_METADATA_KEY)
            if not stored:
                return unverified_result(capsule_id)
            body = self._client.get_object(Bucket=self._bucket, Key=capsule_id)["Body"]
            try:
                actual = sha256_of_chunks(iter(lambda: body.read(HASH_CHUNK_BYTES), b""))
            finally:
                close = getattr(body, "close", None)
                if callable(close):
                    close()
        except Exception as exc:
            return IntegrityResult(
                capsule_id=capsule_id, ok=False, status="error", error=str(exc)
            )
        return compare_digest_result(capsule_id, str(stored), actual)
