from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any

from .worm import (
    SHA256_METADATA_KEY,
    IntegrityResult,
    WormEntry,
    WormReceipt,
    compare_digest_result,
    sha256_of_chunks,
    unverified_result,
)

log = logging.getLogger(__name__)


class AzureWormAdapter:
    """Azure Blob Storage immutable blob WORM adapter.

    Requires the container to have an immutability policy configured. This adapter
    sets none, and a receipt states a lock only when the blob reports its own.
    azure-storage-blob must be installed: pip install novafabric[worm-azure]
    """

    def __init__(self, container_client: Any) -> None:
        # container_client: azure.storage.blob.ContainerClient
        self._container = container_client

    def put(self, capsule_id: str, data: bytes, retention_days: int) -> WormReceipt:
        """Store *data* once. Retention is the container's policy, not *retention_days*.

        The receipt's ``locked_until`` is the end of the ``Locked`` immutability policy
        the blob reports, and ``None`` when it reports none or cannot be read. A
        container-level policy is not shown on a blob, so it gives ``None`` too.
        """
        blob_client = self._container.get_blob_client(capsule_id)
        # verify_integrity compares the content against this digest.
        resp = blob_client.upload_blob(
            data,
            overwrite=False,
            metadata={SHA256_METADATA_KEY: hashlib.sha256(data).hexdigest()},
        )
        return WormReceipt(
            capsule_id=capsule_id,
            backend_type="azure",
            locked_until=self._read_back_lock(capsule_id, blob_client),
            # The SDK sends "version_id": None when the account has no blob versioning.
            backend_confirmation_token=resp.get("version_id") or resp.get("etag") or "",
        )

    @staticmethod
    def _read_back_lock(capsule_id: str, blob_client: Any) -> datetime | None:
        """When the blob's own ``Locked`` policy ends, or ``None``.

        An unlocked policy can be removed again, so it is not reported as a lock. A
        failed read does not raise: the blob is stored and the put cannot be repeated.
        """
        try:
            properties = blob_client.get_blob_properties()
        except Exception as exc:  # noqa: BLE001 -- unread means unverified, never locked
            log.warning(
                "could not read back the immutability policy of %s: %s",
                capsule_id,
                type(exc).__name__,
            )
            return None
        policy = getattr(properties, "immutability_policy", None)
        mode = getattr(policy, "policy_mode", None)
        expiry = getattr(policy, "expiry_time", None)
        if not isinstance(mode, str) or mode.casefold() != "locked":
            return None
        if not isinstance(expiry, datetime):
            return None
        # The service reports UTC.
        return expiry if expiry.tzinfo else expiry.replace(tzinfo=timezone.utc)

    def get(self, capsule_id: str) -> bytes:
        blob_client = self._container.get_blob_client(capsule_id)
        return blob_client.download_blob().readall()  # type: ignore[no-any-return]

    def lock(self, capsule_id: str, hold_id: str) -> None:
        blob_client = self._container.get_blob_client(capsule_id)
        blob_client.set_legal_hold(True)

    def list(self, prefix: str | None = None) -> list[WormEntry]:
        blobs = self._container.list_blobs(name_starts_with=prefix)
        return [
            WormEntry(
                capsule_id=b.name,
                # Unknown: Azure immutability is a container-level policy and
                # list_blobs returns no per-blob retain-until date. Never invented.
                locked_until=None,
                size_bytes=b.size,
            )
            for b in blobs
        ]

    def verify_integrity(self, capsule_id: str) -> IntegrityResult:
        """Stream-hash the blob and compare it with the sha256 ``put`` stored.

        ``ok`` only on a match. A blob stored without that metadata is
        ``unverified`` (its content was not checked), a different digest is a
        ``mismatch``, and a failed request (an absent blob included) is an
        ``error``: none of them is ok.
        """
        try:
            blob_client = self._container.get_blob_client(capsule_id)
            properties = blob_client.get_blob_properties()
            stored = (getattr(properties, "metadata", None) or {}).get(SHA256_METADATA_KEY)
            if not stored:
                return unverified_result(capsule_id)
            # chunks() yields the blob piece by piece: memory stays bounded.
            actual = sha256_of_chunks(blob_client.download_blob().chunks())
        except Exception as exc:
            return IntegrityResult(
                capsule_id=capsule_id, ok=False, status="error", error=str(exc)
            )
        return compare_digest_result(capsule_id, str(stored), actual)
