"""``GCSWormAdapter``: ``get`` checks the recorded digest; a failed ``put`` gives no receipt."""

from __future__ import annotations

import hashlib

import pytest

from novafabric.storage._gcs_worm import GCSWormAdapter
from novafabric.storage.worm import SHA256_METADATA_KEY, WormContentMismatchError


class _Missing(Exception):
    pass


class _Refused(Exception):
    pass


class _Blob:
    """Like the real client: custom metadata is present only on a blob from ``get_blob``."""

    def __init__(self, bucket: _Bucket, name: str) -> None:
        self._bucket, self.name = bucket, name
        self.metadata: dict[str, str] | None = None
        self.generation = 1

    def download_as_bytes(self) -> bytes:
        if self.name not in self._bucket.objects:
            raise _Missing(self.name)
        return self._bucket.objects[self.name][0]

    def upload_from_string(self, data: bytes, checksum: str | None = None) -> None:
        # A bucket retention policy refuses to overwrite a retained object.
        if self.name in self._bucket.objects:
            raise _Refused(self.name)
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


def test_a_refused_overwrite_gives_no_receipt_and_keeps_the_stored_bytes() -> None:
    bucket = _Bucket()
    adapter = GCSWormAdapter(bucket=bucket)
    adapter.put("key", b"first", retention_days=1)
    with pytest.raises(_Refused):
        adapter.put("key", b"second", retention_days=1)
    assert adapter.get("key") == b"first"
    # The store is asked to refuse an upload that was altered on the way.
    assert bucket.checksums == ["crc32c"]
