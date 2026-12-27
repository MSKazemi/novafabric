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
"""Abstract WormAdapter interface for the Object Capsule Store.

Implements the interface specified in ADR-0031 §1, extended with the
``apply_identical()`` method required by cap-002 FR-07 (identical WORM policy
on data + NovaSeal sibling via a single adapter call).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

#: Slack between the writer's clock, which sets when a lock ends, and the store's, which
#: records when the object arrived. It also covers the time a slow upload takes.
_LOCK_AGE_SLACK = timedelta(hours=1)


def lock_covers(locked_until: datetime, stored_at: datetime, retention_days: int) -> bool:
    """True when the lock on an already stored object is as good as a new put's.

    It must be in force now and end no earlier than *retention_days* after *stored_at*,
    when the store recorded the object. A naive datetime is read as UTC.
    """
    if locked_until.tzinfo is None:
        locked_until = locked_until.replace(tzinfo=timezone.utc)
    if stored_at.tzinfo is None:
        stored_at = stored_at.replace(tzinfo=timezone.utc)
    wanted = stored_at + timedelta(days=retention_days) - _LOCK_AGE_SLACK
    return locked_until > datetime.now(tz=timezone.utc) and locked_until >= wanted


@dataclass
class WormPutResult:
    """Result of a WORM put operation."""

    key: str
    confirmation_token: str  # ETag (S3), versionId (Azure), row-id (local)
    #: Unix epoch milliseconds (UTC). ``None`` when the adapter could not confirm a
    #: lock on the stored object (see ``lock_verified``): no date is invented.
    locked_until_ms: int | None
    #: Additive. ``True``: the adapter read back a lock on the stored object that
    #: holds until ``locked_until_ms``. ``False``: it looked and could not confirm
    #: one. ``None``: this adapter does not report it.
    lock_verified: bool | None = None
    #: Additive. ``True``: the operator configured the adapter to accept this object
    #: without a lock on the object itself. Nothing was verified for it, so
    #: ``lock_verified`` stays ``False``, but the store may commit it.
    accepted_unverified: bool = False


class WormAdapter(ABC):
    """Abstract base class for WORM backend adapters (ADR-0031).

    All adapters MUST use COMPLIANCE mode (not GOVERNANCE) for regulated
    deployments.  The chain log (``_capsule_log/``) is explicitly excluded from
    WORM — only data objects and NovaSeal siblings are locked.
    """

    # -----------------------------------------------------------------------
    # Core object operations
    # -----------------------------------------------------------------------

    @abstractmethod
    def put_object(
        self,
        key: str,
        data: bytes,
        sha256_hex: str,
        retention_days: int,
        content_type: str = "application/octet-stream",
    ) -> WormPutResult:
        """Upload *data* to *key* with WORM retention.

        Implementations MUST set the backend-native checksum header so that
        in-flight corruption is detected (FR-15):
        - S3/MinIO/Ceph: ``x-amz-checksum-sha256``, the base64 SHA-256 of *data* alone
        - Azure Blob: ``Content-MD5`` + ``x-ms-meta-sha256``

        Args:
            key:            Object store key.
            data:           Raw bytes to upload.
            sha256_hex:     Content address of *data* (``cas.compute_sha256``). It covers
                            a header too, so it is NOT the SHA-256 of the body and
                            must not be sent as the backend's checksum.
            retention_days: WORM retention in calendar days.
            content_type:   MIME type for Content-Type header.

        Returns:
            WormPutResult with confirmation token and locked_until timestamp.

        Raises:
            CASMismatchError: if backend rejects the checksum (FR-15).
        """

    @abstractmethod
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
        """Upload two objects with identical WORM policy (FR-07).

        Used by ``put_capsule()`` step 2+4 to ensure data object and NovaSeal
        sibling receive the *same* Object Lock policy in a single adapter call.

        Returns:
            Tuple of ``(result_a, result_b)``.
        """

    @abstractmethod
    def get_object(self, key: str) -> bytes:
        """Download and return the raw bytes at *key*."""

    def iter_object_chunks(self, key: str, chunk_size: int = 1 << 20) -> Iterator[bytes]:
        """Yield the bytes :meth:`get_object` returns for *key*, in order, in chunks.

        For hashing an object without holding all of it. This default reads
        the whole object through :meth:`get_object` (so a decorating adapter,
        such as the encrypting one, yields exactly what its ``get_object``
        returns) and only slices it; adapters that can stream from the backend
        override it to keep memory bounded by *chunk_size*.
        """
        data = self.get_object(key)
        for start in range(0, len(data), chunk_size):
            yield data[start : start + chunk_size]

    @abstractmethod
    def put_log_object(self, key: str, data: bytes) -> str:
        """Upload a chain-log object (no WORM policy applied — FR constraint).

        Returns the confirmation token (e.g. ETag).
        """

    @abstractmethod
    def put_log_object_if_absent(self, key: str, data: bytes) -> str:
        """Conditional-PUT: succeed only if *key* does not yet exist.

        Used for first-commit chain writes (FR-02: ``If-None-Match: *``
        semantics).

        Returns:
            Confirmation token.

        Raises:
            ConditionalPutConflict: if key already exists (412 equivalent).
        """

    @abstractmethod
    def list_objects(self, prefix: str) -> list[str]:
        """List all object keys under *prefix* (non-recursive, sorted)."""

    def iter_objects(self, prefix: str) -> Iterator[str]:
        """Stream object keys under *prefix* without materializing them all (ADR-0175).

        The default implementation delegates to :meth:`list_objects`, which is
        adequate for small namespaces and the in-memory adapter. Cloud backends
        override this to yield keys directly from their native paginators so a
        namespace with millions of keys never has to fit in memory (OQ-028).

        Unlike :meth:`list_objects`, this method does **not** guarantee global
        sort order — streaming overrides yield in backend/page order. Callers
        that need sorted output must use :meth:`list_objects`.
        """
        yield from self.list_objects(prefix)

    def iter_objects_with_time(self, prefix: str) -> Iterator[tuple[str, datetime | None]]:
        """Stream keys like :meth:`iter_objects`, each with when the store recorded it.

        ``None`` for an adapter that does not report a time. Reads only the
        listing, never an object.
        """
        for key in self.iter_objects(prefix):
            yield key, None

    @abstractmethod
    def delete_object(self, key: str) -> None:
        """Attempt to delete *key*.

        WORM-locked objects will raise a backend error (FR-07, FR-09).
        This method MUST NOT suppress that error — callers must catch it.
        """

    @abstractmethod
    def object_exists(self, key: str) -> bool:
        """Return True if *key* exists in the backend."""

    def confirm_lock(self, key: str, retention_days: int) -> bool | None:
        """Whether the object already at *key* is held by a retention lock.

        The store asks before it commits an object that it did not upload in the same
        call: such an object may be what a put left behind when its lock could not be
        confirmed. This only reads; nothing is changed or removed.

        Returns ``True``: the backend shows a lock that is in force and lasts at least
        *retention_days* from when it recorded the object (:func:`lock_covers`).
        ``False``: it looked and could not confirm one, and nothing is committed.
        ``None`` (this default): there is no per-object answer, because the adapter
        does not report locks or was configured to accept this object without one, and
        the object is reused. A read that fails raises; it is never an answer.

        An adapter that locks objects must override this, and one that wraps another
        adapter must pass the call on.
        """
        return None

    def lock_refusal_hint(self, key: str) -> str:
        """A sentence that names a way out when *key* is refused for its lock, or ``""``.

        The store adds it to the error. One that wraps another adapter passes it on.
        """
        return ""


# ---------------------------------------------------------------------------
# Sentinel exception for conditional-PUT conflicts
# ---------------------------------------------------------------------------

class ConditionalPutConflict(Exception):
    """Raised by ``put_log_object_if_absent()`` when the key already exists."""

    def __init__(self, key: str) -> None:
        super().__init__(f"Conditional-PUT conflict: key already exists: {key!r}")
        self.key = key
