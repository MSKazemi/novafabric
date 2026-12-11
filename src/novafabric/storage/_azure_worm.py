from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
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


class AzureWormAdapter:
    """Azure Blob Storage immutable blob WORM adapter.

    Requires the container to have an immutability policy configured.
    azure-storage-blob must be installed: pip install novafabric[worm-azure]
    """

    def __init__(self, container_client: Any) -> None:
        # container_client: azure.storage.blob.ContainerClient
        self._container = container_client

    def put(self, capsule_id: str, data: bytes, retention_days: int) -> WormReceipt:
        locked_until = datetime.now(tz=timezone.utc) + timedelta(days=retention_days)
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
            locked_until=locked_until,
            backend_confirmation_token=resp.get("version_id", resp.get("etag", "")),
        )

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
