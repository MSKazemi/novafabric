"""The S3 WORM adapter reports a lock only after reading it back.

``S3WormAdapter.put_object`` sends ``ObjectLockRetainUntilDate`` and then reads the retention
of the version it wrote (``VersionId`` from the put). Two outcomes never mean the same thing:

* the answer shows no lock, or a weaker one (no retention, GOVERNANCE, shorter than asked):
  the unlocked version is removed by its ``VersionId``, then the put raises
  ``WormPolicyViolation``;
* the read itself failed (throttled, denied, network): nothing is proven either way, so
  nothing is removed and the put raises ``WormPolicyViolation`` anyway. The object is never
  reported as done.

A delete without a ``VersionId`` would only add a delete marker on a versioned bucket, so it is
never used. A retry is a new put with its own read-back; it is never answered from an earlier one.

All fakes, no network.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from novafabric.object_capsule_store.exceptions import WormPolicyViolation
from novafabric.object_capsule_store.worm.s3 import S3WormAdapter

_DATA = b"capsule"
_SHA = hashlib.sha256(_DATA).hexdigest()
_DAYS = 30
_VERSION = "v-1"


class _ApiError(Exception):
    """A botocore-shaped error: the code is in ``response["Error"]["Code"]``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _FakeS3:
    """A client whose retention answer the test sets. It records calls."""

    def __init__(
        self,
        retention: Any = None,
        raises: Exception | None = None,
        version_id: str | None = _VERSION,
        refuses_delete: bool = False,
    ) -> None:
        self._refuses_delete = refuses_delete
        self._retention = retention
        self._raises = raises
        self._version_id = version_id
        self.reads: list[dict[str, Any]] = []
        self.deletes: list[dict[str, Any]] = []

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        resp: dict[str, Any] = {"ETag": '"e1"'}
        if self._version_id is not None:
            resp["VersionId"] = self._version_id
        return resp

    def get_object_retention(self, **kwargs: Any) -> dict[str, Any]:
        self.reads.append(kwargs)
        if self._raises is not None:
            raise self._raises
        return self._retention

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        self.deletes.append(kwargs)
        if self._refuses_delete:
            raise _ApiError("AccessDenied")
        return {}


def _retention(mode: str, until: datetime) -> dict[str, Any]:
    return {"Retention": {"Mode": mode, "RetainUntilDate": until}}


def _put(client: _FakeS3) -> Any:
    return S3WormAdapter(bucket="b", client=client).put_object(
        "cap1", _DATA, _SHA, retention_days=_DAYS
    )


def _removed_version(client: _FakeS3) -> list[dict[str, Any]]:
    return [{"Key": d["Key"], "VersionId": d["VersionId"]} for d in client.deletes]


def test_a_lock_the_store_confirms_is_reported_as_verified() -> None:
    until = datetime.now(tz=timezone.utc) + timedelta(days=_DAYS + 1)
    client = _FakeS3(retention=_retention("COMPLIANCE", until))

    receipt = _put(client)

    assert receipt.lock_verified is True
    assert receipt.locked_until_ms == int(until.timestamp() * 1000)
    assert client.reads == [{"Bucket": "b", "Key": "cap1", "VersionId": _VERSION}]
    assert client.deletes == []


@pytest.mark.parametrize(
    "code", ["NoSuchObjectLockConfiguration", "ObjectLockConfigurationNotFoundError"]
)
def test_a_store_that_ignores_the_lock_header_removes_that_version_and_fails(code: str) -> None:
    client = _FakeS3(raises=_ApiError(code))

    with pytest.raises(WormPolicyViolation):
        _put(client)

    assert _removed_version(client) == [{"Key": "cap1", "VersionId": _VERSION}]


def test_a_retention_read_with_no_retention_removes_that_version_and_fails() -> None:
    client = _FakeS3(retention={})

    with pytest.raises(WormPolicyViolation):
        _put(client)

    assert _removed_version(client) == [{"Key": "cap1", "VersionId": _VERSION}]


def test_a_weaker_mode_than_compliance_removes_that_version_and_fails() -> None:
    until = datetime.now(tz=timezone.utc) + timedelta(days=_DAYS + 1)
    client = _FakeS3(retention=_retention("GOVERNANCE", until))

    with pytest.raises(WormPolicyViolation):
        _put(client)

    assert _removed_version(client) == [{"Key": "cap1", "VersionId": _VERSION}]


def test_a_shorter_lock_than_asked_removes_that_version_and_fails() -> None:
    until = datetime.now(tz=timezone.utc) + timedelta(days=1)
    client = _FakeS3(retention=_retention("COMPLIANCE", until))

    with pytest.raises(WormPolicyViolation):
        _put(client)

    assert _removed_version(client) == [{"Key": "cap1", "VersionId": _VERSION}]


@pytest.mark.parametrize(
    "failure",
    [
        _ApiError("SlowDown"),
        _ApiError("AccessDenied"),
        ConnectionError("connection reset"),
    ],
    ids=["throttled", "access-denied", "network"],
)
def test_a_failed_read_proves_nothing_so_nothing_is_removed(failure: Exception) -> None:
    client = _FakeS3(raises=failure)

    with pytest.raises(WormPolicyViolation):
        _put(client)

    assert client.deletes == []


def test_an_unversioned_put_with_no_lock_removes_nothing_and_fails() -> None:
    client = _FakeS3(retention={}, version_id=None)

    with pytest.raises(WormPolicyViolation):
        _put(client)

    assert client.deletes == []


def test_a_retry_after_a_failed_read_is_never_answered_as_done() -> None:
    client = _FakeS3(raises=_ApiError("SlowDown"))
    adapter = S3WormAdapter(bucket="b", client=client)

    with pytest.raises(WormPolicyViolation):
        adapter.put_object("cap1", _DATA, _SHA, retention_days=_DAYS)
    with pytest.raises(WormPolicyViolation):
        adapter.put_object("cap1", _DATA, _SHA, retention_days=_DAYS)

    until = datetime.now(tz=timezone.utc) + timedelta(days=_DAYS + 1)
    client._raises = None
    client._retention = _retention("COMPLIANCE", until)
    receipt = adapter.put_object("cap1", _DATA, _SHA, retention_days=_DAYS)
    assert receipt.lock_verified is True


@pytest.mark.parametrize("answer", ["no-lock", "weaker"])
@pytest.mark.parametrize("refuses_delete", [False, True])
def test_the_error_says_whether_the_version_was_removed(answer: str, refuses_delete: bool) -> None:
    if answer == "no-lock":
        client = _FakeS3(
            raises=_ApiError("NoSuchObjectLockConfiguration"), refuses_delete=refuses_delete
        )
    else:
        until = datetime.now(tz=timezone.utc) + timedelta(days=_DAYS + 1)
        client = _FakeS3(
            retention=_retention("GOVERNANCE", until), refuses_delete=refuses_delete
        )

    with pytest.raises(WormPolicyViolation) as caught:
        _put(client)

    message = str(caught.value)
    assert ("it was removed" in message) is not refuses_delete
    assert ("could not be removed" in message) is refuses_delete
