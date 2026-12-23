from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from .worm import (
    HASH_CHUNK_BYTES,
    SHA256_METADATA_KEY,
    IntegrityResult,
    WormContentMismatchError,
    WormEntry,
    WormReceipt,
    compare_digest_result,
    sha256_of_chunks,
    unverified_result,
)

log = logging.getLogger(__name__)


class WormLockUnverifiedError(Exception):
    """A put whose Object Lock the store did not confirm. The object is not reported as stored."""


#: Answers that say the object or bucket has no Object Lock at all. Only these prove "no lock".
_NO_LOCK_CODES = frozenset(
    {"NoSuchObjectLockConfiguration", "ObjectLockConfigurationNotFoundError"}
)
#: Clock slack allowed when the store's lock date is compared with the one asked for.
_LOCK_SLACK = timedelta(seconds=5)


def _api_error_code(exc: BaseException) -> str:
    """The S3 error code of a botocore-style error, or ``""``."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error")
        if isinstance(error, dict):
            return str(error.get("Code") or "")
    return ""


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
        # The header is only a request: read back the retention of the version this put wrote.
        version_id = str(resp.get("VersionId") or "") or None
        held_until = self._read_back_lock(capsule_id, locked_until, version_id)
        return WormReceipt(
            capsule_id=capsule_id,
            backend_type="s3",
            locked_until=held_until,
            backend_confirmation_token=resp["ETag"],
        )

    def _read_back_lock(self, key: str, wanted: datetime, version_id: str | None) -> datetime:
        """The COMPLIANCE retention the store holds on this version, lasting until *wanted*.

        Raises :class:`WormLockUnverifiedError` otherwise. A failed read removes nothing, since it
        proves nothing; a proven no-lock, weaker or shorter answer removes that version by its
        ``VersionId`` (a delete without one would only add a delete marker on a versioned bucket);
        a put without a ``VersionId`` cannot be read back and removes nothing.
        """
        if version_id is None:
            raise WormLockUnverifiedError(
                f"s3://{self._bucket}/{key}: the put returned no VersionId, so its lock cannot be "
                "read back; nothing was removed"
            )
        target: dict[str, Any] = {"Bucket": self._bucket, "Key": key, "VersionId": version_id}
        try:
            resp = self._client.get_object_retention(**target) or {}
        except Exception as exc:  # noqa: BLE001 -- a failed read proves nothing either way
            code = _api_error_code(exc)
            if code not in _NO_LOCK_CODES:
                raise WormLockUnverifiedError(
                    f"could not read back the Object Lock of s3://{self._bucket}/{key} "
                    f"({code or type(exc).__name__}); nothing was removed"
                ) from exc
            outcome = self._discard_version(target)
            raise WormLockUnverifiedError(
                f"s3://{self._bucket}/{key} has no Object Lock on this version; {outcome}"
            ) from exc
        retention = resp.get("Retention") or {}
        mode = retention.get("Mode")
        until = retention.get("RetainUntilDate")
        if isinstance(until, datetime) and until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        if (
            str(mode).upper() != "COMPLIANCE"
            or not isinstance(until, datetime)
            or until < wanted - _LOCK_SLACK
        ):
            outcome = self._discard_version(target)
            raise WormLockUnverifiedError(
                f"s3://{self._bucket}/{key} is not COMPLIANCE-locked until {wanted.isoformat()} "
                f"(mode={mode!r}, until={until!r}); {outcome}"
            )
        return until

    def _discard_version(self, target: dict[str, Any]) -> str:
        """Best-effort removal of one unlocked version, named by its VersionId.

        Returns what happened, for the error message.
        """
        try:
            self._client.delete_object(**target)
        except Exception as exc:  # noqa: BLE001 -- a locked version refuses the delete
            log.warning(
                "could not remove unconfirmed s3://%s/%s?versionId=%s: %s",
                target["Bucket"],
                target["Key"],
                target["VersionId"],
                _api_error_code(exc) or type(exc).__name__,
            )
            return "it could not be removed and may still be stored"
        return "it was removed"

    def get(self, capsule_id: str) -> bytes:
        resp = self._client.get_object(Bucket=self._bucket, Key=capsule_id)
        data: bytes = resp["Body"].read()
        # Objects stored without the digest (before ``put`` recorded it, or by
        # another writer) cannot be checked and are returned as they are.
        stored = (resp.get("Metadata") or {}).get(SHA256_METADATA_KEY)
        if stored and hashlib.sha256(data).hexdigest() != stored:
            raise WormContentMismatchError(capsule_id)
        return data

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
                lock_resp = self._client.get_object_retention(Bucket=self._bucket, Key=obj["Key"])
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
            return IntegrityResult(capsule_id=capsule_id, ok=False, status="error", error=str(exc))
        return compare_digest_result(capsule_id, str(stored), actual)
