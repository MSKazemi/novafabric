"""The checksum sent to S3 is the SHA-256 of the body, not the content address.

S3 recomputes ``x-amz-checksum-sha256`` over the body and refuses a mismatch with
``BadDigest``. The content address (``cas.compute_sha256``) also covers a header, so
sending it made a service that checks refuse every put. The fake here checks as S3
does, and the expected values are computed from the body with ``hashlib`` only.
"""

from __future__ import annotations

import base64
import hashlib
import io
from typing import Any

import pytest

from novafabric.object_capsule_store.cas import compute_sha256
from novafabric.object_capsule_store.client import ObjectCapsuleStore
from novafabric.object_capsule_store.exceptions import CASMismatchError
from novafabric.object_capsule_store.local_wal import LocalWal
from novafabric.object_capsule_store.models import ReceiptStatus
from novafabric.object_capsule_store.novaseal_client import NovaSealClient
from novafabric.object_capsule_store.worm.s3 import S3WormAdapter


class _S3Error(Exception):
    def __init__(self, code: str, status: int) -> None:
        super().__init__(f"An error occurred ({code})")
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}


class _Body(io.BytesIO):
    def iter_chunks(self, size: int) -> Any:
        return iter(lambda: self.read(size), b"")


class _CheckingS3:
    """A bucket in a dict that verifies the SHA-256 header of a put, as S3 does."""

    def __init__(self, corrupt: bool = False) -> None:
        self.objects: dict[str, bytes] = {}
        self.sent: dict[str, str] = {}
        self._until: dict[str, Any] = {}
        self._corrupt = corrupt

    def put_object(self, **request: Any) -> dict[str, Any]:
        key, body = request["Key"], request["Body"]
        if self._corrupt:
            body = body[:-1] + b"?"
        checksum = request.get("ChecksumSHA256")
        if checksum is not None:
            self.sent[key] = checksum
            if base64.b64decode(checksum) != hashlib.sha256(body).digest():
                raise _S3Error("BadDigest", 400)
        if request.get("IfNoneMatch") == "*" and key in self.objects:
            raise _S3Error("PreconditionFailed", 412)
        self.objects[key] = body
        self._until[key] = request.get("ObjectLockRetainUntilDate")
        return {"ETag": "e", "VersionId": "v1"}

    def get_object_retention(self, **request: Any) -> dict[str, Any]:
        until = self._until[request["Key"]]
        return {"Retention": {"Mode": "COMPLIANCE", "RetainUntilDate": until}}

    def head_object(self, **request: Any) -> dict[str, Any]:
        if request["Key"] not in self.objects:
            raise _S3Error("404", 404)
        return {}

    def get_object(self, **request: Any) -> dict[str, Any]:
        return {"Body": _Body(self.objects[request["Key"]])}

    def get_paginator(self, _operation: str) -> Any:
        return self

    def paginate(self, **request: Any) -> list[dict[str, Any]]:
        return [{"Contents": [{"Key": k} for k in self.objects if k.startswith(request["Prefix"])]}]


def _body_checksum(body: bytes) -> str:
    return base64.b64encode(hashlib.sha256(body).digest()).decode()


@pytest.mark.parametrize("body", [b"", b"capsule", bytes(range(256)) * 5000])
def test_a_put_carries_the_sha256_of_its_body(body: bytes) -> None:
    s3 = _CheckingS3()

    S3WormAdapter("b", client=s3).put_object("k", body, compute_sha256(body), 1)

    assert s3.sent == {"k": _body_checksum(body)}
    assert s3.objects == {"k": body}


def test_each_object_of_a_pair_carries_its_own_checksum() -> None:
    s3 = _CheckingS3()

    S3WormAdapter("b", client=s3).apply_identical(
        "a", b"data", compute_sha256(b"data"), "s", b"{}", compute_sha256(b"{}"), 1
    )

    assert s3.sent == {"a": _body_checksum(b"data"), "s": _body_checksum(b"{}")}


def test_a_body_changed_on_the_way_is_refused_and_not_stored() -> None:
    s3 = _CheckingS3(corrupt=True)

    with pytest.raises(CASMismatchError):
        S3WormAdapter("b", client=s3).put_object("k", b"capsule", compute_sha256(b"capsule"), 1)

    assert s3.objects == {}


def test_a_capsule_round_trips_through_a_store_that_checks(
    mock_novaseal_client: NovaSealClient, mem_wal: LocalWal
) -> None:
    s3 = _CheckingS3()
    store = ObjectCapsuleStore(
        adapter=S3WormAdapter("b", client=s3),
        novaseal_client=mock_novaseal_client,
        wal=mem_wal,
        retention_days=1,
    )

    receipt = store.put_capsule("acme", "run-1", b"capsule")

    assert receipt.status == ReceiptStatus.OK
    assert store.get_capsule("acme", "run-1", receipt.capsule_uri) == b"capsule"
    assert receipt.capsule_sha256 == compute_sha256(b"capsule")  # the address is unchanged
    assert len(s3.sent) == 2  # the capsule and its seal
