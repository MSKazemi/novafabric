# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""AWS S3 / S3-compatible WORM adapter (Object Lock COMPLIANCE mode).

Requires: ``pip install novafabric[worm-s3]``  (boto3 >=1.35, Apache-2.0)
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

from novafabric.object_capsule_store.cas import sha256_to_base64
from novafabric.object_capsule_store.exceptions import CASMismatchError
from novafabric.object_capsule_store.worm.base import (
    ConditionalPutConflict,
    WormAdapter,
    WormPutResult,
)

log = logging.getLogger(__name__)


class S3WormAdapter(WormAdapter):
    """AWS S3 / S3-compatible WORM adapter using Object Lock COMPLIANCE mode.

    The bucket must have Object Lock enabled at creation time.
    """

    def __init__(
        self,
        bucket: str,
        client: Any | None = None,
        endpoint_url: str | None = None,
    ) -> None:
        self._bucket = bucket
        if client is not None:
            self._client: Any = client
        else:
            import boto3

            kwargs: dict[str, Any] = {}
            if endpoint_url:
                kwargs["endpoint_url"] = endpoint_url
            self._client = boto3.client("s3", **kwargs)

    def put_object(
        self,
        key: str,
        data: bytes,
        sha256_hex: str,
        retention_days: int,
        content_type: str = "application/octet-stream",
    ) -> WormPutResult:
        locked_until = datetime.now(tz=timezone.utc) + timedelta(days=retention_days)
        checksum_b64 = sha256_to_base64(sha256_hex)
        try:
            resp = self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
                ChecksumSHA256=checksum_b64,
                ObjectLockMode="COMPLIANCE",
                ObjectLockRetainUntilDate=locked_until,
            )
        except Exception as exc:
            exc_str = str(exc)
            if (
                "InvalidChecksum" in exc_str
                or "BadDigest" in exc_str
                or "XAmzContentSHA256Mismatch" in exc_str
            ):
                raise CASMismatchError(
                    key=key, expected=sha256_hex, observed="<backend_rejected>"
                ) from exc
            raise
        return WormPutResult(
            key=key,
            confirmation_token=resp.get("ETag", ""),
            locked_until_ms=int(locked_until.timestamp() * 1000),
        )

    def apply_identical(
        self,
        key_a: str,
        data_a: bytes,
        sha256_a: str,
        key_b: str,
        data_b: bytes,
        sha256_b: str,
        retention_days: int,
    ) -> tuple[WormPutResult, WormPutResult]:
        result_a = self.put_object(key_a, data_a, sha256_a, retention_days)
        result_b = self.put_object(
            key_b, data_b, sha256_b, retention_days, content_type="application/json"
        )
        return result_a, result_b

    def get_object(self, key: str) -> bytes:
        resp = self._client.get_object(Bucket=self._bucket, Key=key)
        return resp["Body"].read()  # type: ignore[no-any-return]

    def iter_object_chunks(self, key: str, chunk_size: int = 1 << 20) -> Iterator[bytes]:
        """Stream *key* from S3 so peak memory stays near *chunk_size*."""
        resp = self._client.get_object(Bucket=self._bucket, Key=key)
        body = resp["Body"]
        try:
            for chunk in body.iter_chunks(chunk_size):
                if chunk:
                    yield chunk
        finally:
            body.close()

    def put_log_object(self, key: str, data: bytes) -> str:
        resp = self._client.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=data,
            ContentType="application/json",
        )
        return str(resp.get("ETag", ""))

    def put_log_object_if_absent(self, key: str, data: bytes) -> str:
        """Conditional PUT (``If-None-Match: *``).

        Only a backend answer that the key already exists becomes
        :class:`ConditionalPutConflict`; that is read from the error's code and
        HTTP status (:func:`_is_precondition_failed`). Matching on the message
        text read a timeout or connection error as a conflict whenever the
        request URL held ``412``, and chain keys are zero-padded versions under
        UUID path segments (``.../0000000412.json``), so a failed write was
        retried as "another writer won" and finally reported as
        ``ChainCommitConflict`` with the real error lost.
        """
        try:
            resp = self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=data,
                ContentType="application/json",
                IfNoneMatch="*",
            )
            return str(resp.get("ETag", ""))
        except Exception as exc:
            if _is_precondition_failed(exc):
                raise ConditionalPutConflict(key) from exc
            raise

    def iter_objects(self, prefix: str) -> Iterator[str]:
        """Stream keys page-by-page via the S3 paginator (ADR-0175).

        boto3 pages at 1000 keys by default, so peak memory stays bounded even
        for namespaces with millions of objects — nothing is accumulated here.
        """
        kwargs: dict[str, Any] = {"Bucket": self._bucket, "Prefix": prefix}
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(**kwargs):
            for obj in page.get("Contents", []):
                yield obj["Key"]

    def list_objects(self, prefix: str) -> list[str]:
        return sorted(self.iter_objects(prefix))

    def delete_object(self, key: str) -> None:
        self._client.delete_object(Bucket=self._bucket, Key=key)

    def object_exists(self, key: str) -> bool:
        """True if *key* exists; False only when S3 says it does not.

        Any other failure (AccessDenied, throttling, a timeout) is raised: it
        used to read as "absent", so wrong credentials looked like the wrong
        bucket on restore and a transient HEAD error re-PUT the object (review
        storage-backup-17).
        """
        try:
            self._client.head_object(Bucket=self._bucket, Key=key)
            return True
        except Exception as exc:
            if _is_not_found(exc):
                return False
            raise


def _is_not_found(exc: Exception) -> bool:
    """True for boto3 ``ClientError`` shapes that mean "object does not exist"."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    code = str(response.get("Error", {}).get("Code", ""))
    return code in ("404", "NoSuchKey", "NotFound")


def _is_precondition_failed(exc: Exception) -> bool:
    """True for a boto3 ``ClientError`` saying a conditional write found the key present.

    Decided from the structured response only (error code, or HTTP status 412),
    never from ``str(exc)``: botocore's connection and timeout errors carry the
    request URL, object key included, in their message.
    """
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    error = response.get("Error")
    code = str(error.get("Code", "")) if isinstance(error, dict) else ""
    if code in ("PreconditionFailed", "ConditionalRequestFailed", "412"):
        return True
    metadata = response.get("ResponseMetadata")
    return isinstance(metadata, dict) and metadata.get("HTTPStatusCode") == 412
