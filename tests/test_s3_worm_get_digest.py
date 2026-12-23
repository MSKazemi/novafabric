"""``S3WormAdapter.get`` checks the recorded digest, when the object has one."""

from __future__ import annotations

import hashlib
import io

import pytest

from novafabric.storage._s3_worm import S3WormAdapter
from novafabric.storage.worm import SHA256_METADATA_KEY, WormContentMismatchError


class _Client:
    def __init__(self, body: bytes, metadata: dict[str, str] | None) -> None:
        self.body = body
        self.metadata = metadata

    def get_object(self, **_: object) -> dict[str, object]:
        response: dict[str, object] = {"Body": io.BytesIO(self.body)}
        if self.metadata is not None:
            response["Metadata"] = self.metadata
        return response


def _get(body: bytes, metadata: dict[str, str] | None) -> bytes:
    return S3WormAdapter("bucket", client=_Client(body, metadata)).get("key")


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
