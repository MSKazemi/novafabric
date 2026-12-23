"""``GCSWormAdapter``: ``get`` checks the recorded digest; ``put`` never replaces an object."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from novafabric.storage._gcs_worm import GCSWormAdapter
from novafabric.storage.worm import (
    SHA256_METADATA_KEY,
    WormContentConflictError,
    WormContentMismatchError,
)

_CREATED = datetime(2026, 1, 1, tzinfo=timezone.utc)


class _Missing(Exception):
    pass


class _PreconditionFailed(Exception):
    code = 412


class _Blob:
    """Like the real client: custom metadata is present only on a blob from ``get_blob``."""

    def __init__(self, bucket: _Bucket, name: str) -> None:
        self._bucket, self.name = bucket, name
        self.metadata: dict[str, str] | None = None
        self.generation = 1
        self.time_created = _CREATED
        self.retention_expiration_time: datetime | None = None

    def download_as_bytes(self) -> bytes:
        if self.name not in self._bucket.objects:
            raise _Missing(self.name)
        return self._bucket.objects[self.name][0]

    def upload_from_string(
        self, data: bytes, checksum: str | None = None, if_generation_match: int | None = None
    ) -> None:
        # No retention policy: only the precondition stops a replacement.
        if if_generation_match == 0 and self.name in self._bucket.objects:
            raise _PreconditionFailed(self.name)
        self._bucket.objects[self.name] = (data, self.metadata)
        self._bucket.checksums.append(checksum)


class _Bucket:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, dict[str, str] | None]] = {}
        self.checksums: list[str | None] = []

    def blob(self, name: str) -> _Blob:
        return _Blob(self, name)

    def get_blob(self, name: str) -> _Blob | None:
        if name not in self.objects:
            return None
        blob = _Blob(self, name)
        blob.metadata = self.objects[name][1]
        return blob


def _get(body: bytes, metadata: dict[str, str] | None) -> bytes:
    bucket = _Bucket()
    bucket.objects["key"] = (body, metadata)
    return GCSWormAdapter(bucket=bucket).get("key")


def test_bytes_matching_the_recorded_digest_are_returned() -> None:
    digest = hashlib.sha256(b"payload").hexdigest()
    assert _get(b"payload", {SHA256_METADATA_KEY: digest}) == b"payload"


def test_bytes_not_matching_the_recorded_digest_raise() -> None:
    digest = hashlib.sha256(b"payload").hexdigest()
    with pytest.raises(WormContentMismatchError):
        _get(b"pay", {SHA256_METADATA_KEY: digest})


@pytest.mark.parametrize("metadata", [None, {}, {"other": "x"}], ids=["none", "empty", "other"])
def test_an_object_without_a_recorded_digest_is_still_returned(
    metadata: dict[str, str] | None,
) -> None:
    assert _get(b"payload", metadata) == b"payload"


def test_a_missing_object_still_raises_the_client_error() -> None:
    with pytest.raises(_Missing):
        GCSWormAdapter(bucket=_Bucket()).get("key")


def test_other_bytes_under_an_existing_id_are_refused_and_not_stored() -> None:
    bucket = _Bucket()
    adapter = GCSWormAdapter(bucket=bucket)
    adapter.put("key", b"first", retention_days=1)
    with pytest.raises(WormContentConflictError):
        adapter.put("key", b"second", retention_days=1)
    assert adapter.get("key") == b"first"
    # The store is asked to refuse an upload that was altered on the way.
    assert bucket.checksums == ["crc32c"]


def test_the_same_bytes_again_succeed_without_a_write_or_a_longer_date() -> None:
    bucket = _Bucket()
    adapter = GCSWormAdapter(bucket=bucket)
    adapter.put("key", b"first", retention_days=1)
    receipt = adapter.put("key", b"first", retention_days=30)
    assert receipt.locked_until is None  # no retention policy, so no lock
    assert bucket.checksums == ["crc32c"]


def test_a_repeated_put_reports_the_retention_date_the_bucket_holds() -> None:
    until = _CREATED + timedelta(days=7)

    class _Locked(_Bucket):
        def get_blob(self, name: str) -> _Blob | None:
            blob = super().get_blob(name)
            if blob is not None:
                blob.retention_expiration_time = until
            return blob

    adapter = GCSWormAdapter(bucket=_Locked())
    adapter.put("key", b"first", retention_days=1)
    assert adapter.put("key", b"first", retention_days=30).locked_until == until
