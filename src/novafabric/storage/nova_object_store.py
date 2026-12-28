"""S3-API abstraction using boto3 with configurable endpoint_url.

No minio SDK imports.  All writes go via boto3 with endpoint_url from config.
cap-009 / ADR-0066.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from novafabric.proxy._url import redacted_url

logger = logging.getLogger(__name__)


class ObjectListingIncompleteError(Exception):
    """An S3 listing could not be followed to its last page."""


class ObjectLockNotSupportedError(Exception):
    """Raised when the S3 backend does not support Object Lock COMPLIANCE mode."""


class ObjectLockModeError(ObjectLockNotSupportedError):
    """Object Lock is enabled, but the default retention is not COMPLIANCE (M8).

    GOVERNANCE retention can be bypassed by any principal holding
    ``s3:BypassGovernanceRetention``; no default retention means objects written
    without a per-object lock (as :meth:`NovaObjectStore.put_object` writes
    them) are not locked at all. Neither is WORM. ``info`` carries the truthful
    :meth:`NovaObjectStore.inspect_object_lock` result.
    """

    def __init__(self, message: str, info: dict[str, Any]) -> None:
        super().__init__(message)
        self.info = info


#: ``object_lock`` value when Object Lock is enabled but no default retention rule
#: exists (``Rule.DefaultRetention`` absent).
NO_DEFAULT_RETENTION = "none"

#: S3 error codes meaning "this bucket has no Object Lock configuration".
_NO_OBJECT_LOCK_CODES = ("ObjectLockConfigurationNotFoundError", "NoSuchObjectLockConfiguration")


def _error_code(exc: BaseException) -> str:
    """The S3 error code of a botocore ``ClientError``, or ``""``."""
    response = getattr(exc, "response", None)
    error = response.get("Error") if isinstance(response, dict) else None
    code = error.get("Code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else ""


def _is_no_object_lock_error(exc: BaseException) -> bool:
    """True when *exc* is S3's "no Object Lock configuration" error.

    botocore puts the S3 error code in ``exc.response["Error"]["Code"]`` and raises
    a plain ``ClientError`` for codes its service model does not name, which
    includes this one; matching on the class name alone never matched a real
    bucket, so a bucket without Object Lock was reported as a connection error.
    """
    response = getattr(exc, "response", None)
    error = response.get("Error") if isinstance(response, dict) else None
    code = error.get("Code") if isinstance(error, dict) else None
    if isinstance(code, str) and code in _NO_OBJECT_LOCK_CODES:
        return True
    name = type(exc).__name__
    return any(known in name for known in _NO_OBJECT_LOCK_CODES)


class NovaObjectStore:
    """S3-compatible object store abstraction.

    Works with AWS S3, MinIO, Ceph RGW, and any S3-compatible backend.
    Configure via NOVA_S3_ENDPOINT_URL, NOVA_S3_BUCKET, NOVA_S3_ACCESS_KEY,
    NOVA_S3_SECRET_KEY.  cap-009 / ADR-0066.
    """

    def __init__(
        self,
        endpoint_url: str | None = None,
        bucket: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        client_options: dict[str, Any] | None = None,
    ) -> None:
        """*client_options* are ``botocore.config.Config`` arguments (timeouts, retries)."""
        self._client_options = client_options
        self.endpoint_url = endpoint_url or os.getenv("NOVA_S3_ENDPOINT_URL")
        self.bucket = bucket or os.getenv("NOVA_S3_BUCKET", "nova-capsules")
        self.access_key = access_key or os.getenv("NOVA_S3_ACCESS_KEY")
        self.secret_key = secret_key or os.getenv("NOVA_S3_SECRET_KEY")
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                import boto3
            except ImportError as exc:
                raise ImportError(
                    "boto3 required for NovaObjectStore. "
                    "Install with: pip install novafabric[scale]"
                ) from exc

            kwargs: dict[str, Any] = {"service_name": "s3"}
            if self.endpoint_url:
                kwargs["endpoint_url"] = self.endpoint_url
            if self.access_key and self.secret_key:
                kwargs["aws_access_key_id"] = self.access_key
                kwargs["aws_secret_access_key"] = self.secret_key
            if self._client_options:
                from botocore.config import Config

                kwargs["config"] = Config(**self._client_options)
            self._client = boto3.client(**kwargs)
        return self._client

    def inspect_object_lock(self) -> dict[str, Any]:
        """Report the bucket's Object Lock posture as S3 states it (M8).

        ``object_lock`` is the default-retention mode read from
        ``ObjectLockConfiguration.Rule.DefaultRetention.Mode`` --
        ``"COMPLIANCE"``, ``"GOVERNANCE"``, or ``"none"`` when Object Lock is
        enabled without a default retention rule. Raises
        :class:`ObjectLockNotSupportedError` when Object Lock is not enabled.
        """
        client = self._get_client()
        try:
            resp = client.get_object_lock_configuration(Bucket=self.bucket)
        except Exception as exc:
            # Surface the S3 "no Object Lock configuration" error as our domain error.
            # botocore raises a plain ``ClientError`` for it (S3's service model has no
            # modeled exception of that name), so the code is read from the response;
            # the class name is still checked for clients that do model it.
            if _is_no_object_lock_error(exc):
                raise ObjectLockNotSupportedError(
                    f"Bucket {self.bucket!r} has no Object Lock configuration"
                ) from exc
            raise
        config = resp.get("ObjectLockConfiguration") or {}
        if config.get("ObjectLockEnabled") != "Enabled":
            raise ObjectLockNotSupportedError(
                f"Bucket {self.bucket!r} does not have Object Lock enabled"
            )
        retention = (config.get("Rule") or {}).get("DefaultRetention") or {}
        mode = retention.get("Mode") or NO_DEFAULT_RETENTION
        return {
            "bucket": self.bucket,
            "object_lock": str(mode),
            "default_retention": (
                {"days": retention.get("Days"), "years": retention.get("Years")}
                if retention
                else None
            ),
            "endpoint": redacted_url(self.endpoint_url) if self.endpoint_url else None,
        }

    def validate(self) -> dict[str, Any]:
        """Verify the bucket's default retention is Object Lock COMPLIANCE mode.

        Returns the :meth:`inspect_object_lock` info on success. Raises
        :class:`ObjectLockNotSupportedError` when Object Lock is off, and its
        subclass :class:`ObjectLockModeError` -- naming the mode actually found --
        when the default retention is GOVERNANCE or absent (M8: this used to
        report ``COMPLIANCE`` for any bucket with Object Lock enabled).
        """
        info = self.inspect_object_lock()
        mode = info["object_lock"]
        if mode == "COMPLIANCE":
            return info
        found = (
            "no default retention"
            if mode == NO_DEFAULT_RETENTION
            else f"default retention mode {mode}"
        )
        raise ObjectLockModeError(
            f"Bucket {self.bucket!r} has Object Lock enabled but {found}, not "
            "COMPLIANCE: GOVERNANCE retention is bypassable "
            "(s3:BypassGovernanceRetention), and without a default retention "
            "objects written without a per-object lock are not locked. Set a "
            "COMPLIANCE default retention rule on the bucket.",
            info,
        )

    def put_object(
        self,
        key: str,
        data: bytes,
        metadata: dict[str, str] | None = None,
    ) -> str:
        """Put an object; returns ETag string."""
        client = self._get_client()
        kwargs: dict[str, Any] = {
            "Bucket": self.bucket,
            "Key": key,
            "Body": data,
        }
        if metadata:
            kwargs["Metadata"] = {k: str(v) for k, v in metadata.items()}
        resp = client.put_object(**kwargs)
        return str(resp.get("ETag", ""))

    def delete_object(self, key: str) -> None:
        """Delete a PII payload object (GOVERNANCE mode allows deletion)."""
        client = self._get_client()
        client.delete_object(Bucket=self.bucket, Key=key)

    def get_object_retention(self, key: str) -> dict[str, Any]:
        """The Object Lock retention S3 reports for *key*, read from its head.

        ``mode`` is ``"COMPLIANCE"``, ``"GOVERNANCE"`` or None; ``retain_until`` is the
        timezone-aware end of the retention or None. A missing key raises.
        """
        client = self._get_client()
        resp = client.head_object(Bucket=self.bucket, Key=key)
        return {
            "key": key,
            "mode": resp.get("ObjectLockMode"),
            "retain_until": resp.get("ObjectLockRetainUntilDate"),
        }

    def get_object_metadata(self, key: str) -> dict[str, Any]:
        """Get object metadata without downloading content."""
        client = self._get_client()
        resp = client.head_object(Bucket=self.bucket, Key=key)
        return {
            "key": key,
            "size": resp.get("ContentLength"),
            "etag": resp.get("ETag"),
        }

    def put_object_if_absent(self, key: str, data: bytes) -> bool:
        """Create *key* with ``If-None-Match: *``. False when it already exists.

        Every other failure raises, including the 409 a store answers to two
        conditional writes in flight: the caller cannot tell from it what is stored.
        """
        client = self._get_client()
        try:
            client.put_object(Bucket=self.bucket, Key=key, Body=data, IfNoneMatch="*")
        except Exception as exc:
            if _error_code(exc) == "PreconditionFailed":
                return False
            raise
        return True

    def put_object_from_file(self, key: str, path: Path) -> None:
        """Put the content of *path* under *key* without reading it into memory."""
        client = self._get_client()
        with path.open("rb") as body:
            client.put_object(Bucket=self.bucket, Key=key, Body=body)

    def read_object_chunks(
        self, key: str, chunk_size: int = 1024 * 1024
    ) -> Iterator[bytes] | None:
        """The content of *key* in chunks, or None when there is no such key.

        Any other failure raises (a missing bucket is not a missing key).
        """
        client = self._get_client()
        try:
            body = client.get_object(Bucket=self.bucket, Key=key)["Body"]
        except Exception as exc:
            if _error_code(exc) == "NoSuchKey":
                return None
            raise

        def _chunks() -> Iterator[bytes]:
            try:
                while chunk := body.read(chunk_size):
                    yield chunk
            finally:
                body.close()

        return _chunks()

    def object_exists(self, key: str) -> bool:
        """Whether *key* is stored. Asked as a listing: ``HeadObject`` answers 404
        for a missing bucket as well as for a missing key."""
        client = self._get_client()
        resp = client.list_objects_v2(Bucket=self.bucket, Prefix=key, MaxKeys=1)
        return any(item["Key"] == key for item in resp.get("Contents", []))

    def list_keys(self, prefix: str) -> Iterator[str]:
        """Every key under *prefix*; raises like :meth:`list_entries`."""
        for key, _size, _etag in self.list_entries(prefix):
            yield key

    def list_entries(self, prefix: str) -> Iterator[tuple[str, int | None, str | None]]:
        """``(key, size, ETag)`` of every object under *prefix*, across all pages.

        Raises:
            ObjectListingIncompleteError: a truncated page gives no new
                continuation token.
        """
        client = self._get_client()
        kwargs: dict[str, Any] = {"Bucket": self.bucket, "Prefix": prefix}
        followed: set[str] = set()
        while True:
            resp = client.list_objects_v2(**kwargs)
            for item in resp.get("Contents", []):
                yield item["Key"], item.get("Size"), item.get("ETag")
            if not resp.get("IsTruncated"):
                return
            token = resp.get("NextContinuationToken")
            if not token or token in followed:
                raise ObjectListingIncompleteError(
                    f"bucket {self.bucket!r}: a truncated listing page "
                    "gave no new continuation token"
                )
            followed.add(token)
            kwargs["ContinuationToken"] = token
