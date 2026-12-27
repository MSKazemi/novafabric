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

import hashlib
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any

from novafabric.object_capsule_store.cas import sha256_to_base64
from novafabric.object_capsule_store.exceptions import CASMismatchError, WormPolicyViolation
from novafabric.object_capsule_store.worm.base import (
    ConditionalPutConflict,
    WormAdapter,
    WormPutResult,
    lock_covers,
)

log = logging.getLogger(__name__)

#: Clock slack allowed when the store's lock date is compared with the one asked for.
_LOCK_SLACK = timedelta(seconds=5)

#: Answers that say the object or bucket has no Object Lock at all. Only these prove "no lock";
#: any other read failure is not evidence either way.
_NO_LOCK_CODES = frozenset(
    {"NoSuchObjectLockConfiguration", "ObjectLockConfigurationNotFoundError"}
)


def _api_error_code(exc: BaseException) -> str:
    """The S3 error code of a botocore-style error, or ``""``."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error")
        if isinstance(error, dict):
            return str(error.get("Code") or "")
    return ""


#: Until when an object body may still be read, for a caller that cannot wait as long
#: as a writer does. Not set: a body is read for as long as it keeps arriving.
_READ_UNTIL: ContextVar[float | None] = ContextVar("nova_s3_read_until", default=None)


@contextmanager
def reading_until(deadline: float) -> Iterator[None]:
    """Cut off, at *deadline* (``time.monotonic()``), an object body still being read.

    A read timeout limits the wait for the next bytes, not for the whole body, and one
    ``read(n)`` returns only when it has all *n*: a body that drips has no other end.
    A read that was cut off raises ``TimeoutError``. Only the bodies of objects read by
    this thread (or task) are affected: not a response's headers, and not a listing.
    """
    token = _READ_UNTIL.set(deadline)
    try:
        yield
    finally:
        _READ_UNTIL.reset(token)


def _shut(body: Any, cut: threading.Event) -> None:
    """End the read that is blocked on *body*'s socket, and say so in *cut*."""
    cut.set()  # before the socket: the reader can wake at once
    try:
        body._raw_stream.shutdown()  # urllib3 >= 2.3
    except AttributeError:
        cut.clear()
        log.warning("a slow object read cannot be cut off: it needs urllib3 2.3 or newer")
    except (OSError, RuntimeError, ValueError):
        cut.clear()  # read to the end meanwhile, and the connection given back


@contextmanager
def _cut_off(body: Any) -> Iterator[None]:
    deadline = _READ_UNTIL.get()
    if deadline is None:
        yield
        return
    cut = threading.Event()
    timer = threading.Timer(max(0.0, deadline - time.monotonic()), _shut, (body, cut))
    timer.daemon = True
    timer.start()
    stopped = "the object read was cut off at its deadline"
    try:
        yield
    except Exception as exc:
        if cut.is_set():
            raise TimeoutError(stopped) from exc
        raise
    else:
        # A body with no length and no chunking ends at the cut as if it were whole.
        if cut.is_set():
            raise TimeoutError(stopped)
    finally:
        timer.cancel()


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
        # S3 checks this against the SHA-256 of the body alone. *sha256_hex* is the content
        # address, which also covers a header (cas.canonical_bytes): sent here, it would be
        # refused as BadDigest on every put.
        checksum_b64 = sha256_to_base64(hashlib.sha256(data).hexdigest())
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
        # The header is only a request. Read back the retention of the version this put wrote.
        version_id = str(resp.get("VersionId") or "") or None
        held_until = self._read_back_lock(key, locked_until, version_id)
        return WormPutResult(
            key=key,
            confirmation_token=resp.get("ETag", ""),
            locked_until_ms=int(held_until.timestamp() * 1000),
            lock_verified=True,
        )

    def _read_back_lock(self, key: str, wanted: datetime, version_id: str | None) -> datetime:
        """The COMPLIANCE retention the store holds on this version, lasting until *wanted*.

        Raises :class:`WormPolicyViolation` otherwise, and the caller never reports the object
        as stored. What is removed depends on what the answer proves:

        * the read itself failed (throttled, denied, network error): nothing is proven, so
          nothing is removed. The object stays as the put left it, unverified;
        * the answer shows no lock, no retention, a weaker mode, or a shorter lock: that
          version is removed by ``VersionId``. A delete without a ``VersionId`` is never used:
          on a versioned bucket it only adds a delete marker and leaves the version in place.
          A locked version refuses the delete, which is also safe;
        * the put returned no ``VersionId``: the version cannot be named, so nothing is
          removed and the object stays unverified.

        A retry is a new put with its own read-back. Nothing here accepts an earlier answer.
        A caller that finds the object already stored asks :meth:`confirm_lock` instead.
        """
        if version_id is None:
            raise WormPolicyViolation(
                f"s3://{self._bucket}/{key}: the put returned no VersionId, so its lock cannot "
                "be read back; nothing was removed"
            )
        target: dict[str, Any] = {"Bucket": self._bucket, "Key": key, "VersionId": version_id}
        try:
            resp = self._client.get_object_retention(**target) or {}
        except Exception as exc:  # noqa: BLE001 -- a failed read proves nothing either way
            if _api_error_code(exc) not in _NO_LOCK_CODES:
                raise WormPolicyViolation(
                    f"could not read back the Object Lock of s3://{self._bucket}/{key} "
                    f"({_api_error_code(exc) or type(exc).__name__}); nothing was removed"
                ) from exc
            outcome = self._discard_version(target)
            raise WormPolicyViolation(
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
            raise WormPolicyViolation(
                f"s3://{self._bucket}/{key} is not COMPLIANCE-locked until {wanted.isoformat()} "
                f"(mode={mode!r}, until={until!r}); {outcome}"
            )
        return until

    def confirm_lock(self, key: str, retention_days: int) -> bool:
        """Read the COMPLIANCE retention of the current version of *key*.

        Unlike the read-back of a put, nothing is ever removed: this object was not
        written by the caller and may already be committed. A read that fails for any
        reason but "no Object Lock" raises the client's own error.
        """
        head = self._client.head_object(Bucket=self._bucket, Key=key)
        version_id = str(head.get("VersionId") or "")
        stored_at = head.get("LastModified")
        if not version_id or not isinstance(stored_at, datetime):
            return False
        try:
            resp = (
                self._client.get_object_retention(
                    Bucket=self._bucket, Key=key, VersionId=version_id
                )
                or {}
            )
        except Exception as exc:
            if _api_error_code(exc) in _NO_LOCK_CODES:
                return False
            raise
        retention = resp.get("Retention") or {}
        until = retention.get("RetainUntilDate")
        return (
            str(retention.get("Mode")).upper() == "COMPLIANCE"
            and isinstance(until, datetime)
            and lock_covers(until, stored_at, retention_days)
        )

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
        body = resp["Body"]
        with _cut_off(body):
            return body.read()  # type: ignore[no-any-return]

    def iter_object_chunks(self, key: str, chunk_size: int = 1 << 20) -> Iterator[bytes]:
        """Stream *key* from S3 so peak memory stays near *chunk_size*."""
        resp = self._client.get_object(Bucket=self._bucket, Key=key)
        body = resp["Body"]
        try:
            with _cut_off(body):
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

    def iter_objects_with_time(self, prefix: str) -> Iterator[tuple[str, datetime | None]]:
        """Keys with their ``LastModified``, page by page, as :meth:`iter_objects`."""
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                yield obj["Key"], obj.get("LastModified")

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
