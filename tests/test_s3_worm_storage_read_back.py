"""The export-path S3 WORM adapter reads its lock back before it reports one.

``novafabric.storage._s3_worm.S3WormAdapter.put`` sent ``ObjectLockRetainUntilDate`` and returned
the date it computed. It now reads back the retention of the version it wrote, with the same rules as
``object_capsule_store.worm.s3``: a proven no-lock or weaker answer removes that version by
``VersionId`` and fails; a failed read removes nothing and fails; nothing is reported as locked
unless the store confirms it. All fakes, no network.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from novafabric.storage._s3_worm import S3WormAdapter, WormLockUnverifiedError

_DAYS = 30
_VERSION = "v-9"


class _ApiError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _FakeS3:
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
    return S3WormAdapter(bucket="b", client=client).put("cap1", b"capsule", retention_days=_DAYS)


def test_a_lock_the_store_confirms_is_reported_with_the_store_date() -> None:
    until = datetime.now(tz=timezone.utc) + timedelta(days=_DAYS + 1)
    client = _FakeS3(retention=_retention("COMPLIANCE", until))

    receipt = _put(client)

    assert receipt.locked_until == until
    assert client.reads == [{"Bucket": "b", "Key": "cap1", "VersionId": _VERSION}]
    assert client.deletes == []


def test_a_store_that_ignores_the_lock_header_removes_that_version_and_fails() -> None:
    client = _FakeS3(raises=_ApiError("NoSuchObjectLockConfiguration"))

    with pytest.raises(WormLockUnverifiedError):
        _put(client)

    assert client.deletes == [{"Bucket": "b", "Key": "cap1", "VersionId": _VERSION}]


def test_a_weaker_or_shorter_lock_removes_that_version_and_fails() -> None:
    until = datetime.now(tz=timezone.utc) + timedelta(days=1)
    client = _FakeS3(retention=_retention("COMPLIANCE", until))

    with pytest.raises(WormLockUnverifiedError):
        _put(client)

    assert client.deletes == [{"Bucket": "b", "Key": "cap1", "VersionId": _VERSION}]


@pytest.mark.parametrize(
    "failure",
    [_ApiError("SlowDown"), _ApiError("AccessDenied"), ConnectionError("reset")],
    ids=["throttled", "access-denied", "network"],
)
def test_a_failed_read_proves_nothing_so_nothing_is_removed(failure: Exception) -> None:
    client = _FakeS3(raises=failure)

    with pytest.raises(WormLockUnverifiedError):
        _put(client)

    assert client.deletes == []


def test_a_put_without_a_version_id_removes_nothing_and_fails() -> None:
    client = _FakeS3(retention={}, version_id=None)

    with pytest.raises(WormLockUnverifiedError):
        _put(client)

    assert client.deletes == []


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

    with pytest.raises(WormLockUnverifiedError) as caught:
        _put(client)

    message = str(caught.value)
    assert ("it was removed" in message) is not refuses_delete
    assert ("could not be removed" in message) is refuses_delete
