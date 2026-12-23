"""Checks run against a fake with S3 Object Lock's versioned semantics.

Object Lock requires versioning: a DELETE without ``VersionId`` only adds a
delete marker and a PUT to the same key only adds a version, both succeeding on
a locked object. Only an operation on the locked *version* is refused.
"""

from __future__ import annotations

import copy
import importlib
import io
from datetime import datetime, timezone
from typing import Any

from nova_worm_conformance.report import TestRecord


class FakeVersionedS3:
    """In-memory versioned bucket; each flag switches one protection off."""

    def __init__(
        self,
        *,
        enforce_retention: bool = True,
        enforce_hold: bool = True,
        lifecycle: list[dict[str, Any]] | None = None,
    ) -> None:
        self.enforce_retention = enforce_retention
        self.enforce_hold = enforce_hold
        self.lifecycle = copy.deepcopy(lifecycle)
        self.versions: dict[str, dict[str, Any]] = {}
        self._next = 0

    def _locked(self, version: dict[str, Any]) -> bool:
        until = version["until"]
        retained = until is not None and until > datetime.now(tz=timezone.utc)
        return (self.enforce_retention and retained) or (self.enforce_hold and version["hold"])

    def _latest(self, key: str) -> str:
        return [v for v, obj in self.versions.items() if obj["key"] == key][-1]

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict[str, Any]:
        self._next += 1
        version_id = f"v{self._next}"
        self.versions[version_id] = {
            "key": Key,
            "body": Body,
            "until": kw.get("ObjectLockRetainUntilDate"),
            "hold": False,
        }
        return {"ETag": version_id, "VersionId": version_id}

    def get_object(self, *, Bucket: str, Key: str, VersionId: str) -> dict[str, Any]:
        return {"Body": io.BytesIO(self.versions[VersionId]["body"])}

    def delete_object(
        self, *, Bucket: str, Key: str, VersionId: str | None = None, **kw: Any
    ) -> dict[str, Any]:
        if VersionId is None:
            return {"DeleteMarker": True}
        if self._locked(self.versions[VersionId]):
            raise RuntimeError("AccessDenied: object is locked")
        del self.versions[VersionId]
        return {}

    def put_object_legal_hold(
        self, *, Bucket: str, Key: str, LegalHold: dict[str, str], VersionId: str | None = None
    ) -> None:
        self.versions[VersionId or self._latest(Key)]["hold"] = LegalHold["Status"] == "ON"

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._latest(Key)
        return {}

    def get_bucket_lifecycle_configuration(self, *, Bucket: str) -> dict[str, Any]:
        if self.lifecycle is None:
            raise RuntimeError("NoSuchLifecycleConfiguration")
        return {"Rules": copy.deepcopy(self.lifecycle)}

    def put_bucket_lifecycle_configuration(
        self, *, Bucket: str, LifecycleConfiguration: dict[str, Any]
    ) -> None:
        self.lifecycle = copy.deepcopy(LifecycleConfiguration["Rules"])

    def delete_bucket_lifecycle(self, *, Bucket: str) -> None:
        self.lifecycle = None


def _run(name: str, client: Any) -> TestRecord:
    module = importlib.import_module(f"nova_worm_conformance.tests.{name}")
    record: TestRecord = module.run(client, "bucket", "sec-17a-4", "s3", "unknown")
    return record


DELETE_CHECKS = (
    "test_root_cannot_delete_locked_object",
    "test_governance_bypass_does_not_apply_in_compliance_mode",
)
OVERWRITE_CHECK = "test_overwrite_in_place_rejected_for_locked_object"
HOLD_CHECKS = (
    "test_legal_hold_blocks_deletion_after_retention_expiry",
    "test_legal_hold_release_required_before_deletion",
)


def test_compliant_versioned_backend_passes() -> None:
    for name in DELETE_CHECKS + (OVERWRITE_CHECK,) + HOLD_CHECKS:
        record = _run(name, FakeVersionedS3())
        assert record.passed, f"{name}: {record.error}"


def test_backend_without_retention_fails() -> None:
    for name in DELETE_CHECKS:
        assert not _run(name, FakeVersionedS3(enforce_retention=False)).passed, name


def test_backend_replacing_objects_in_place_fails_overwrite_check() -> None:
    class Unversioned(FakeVersionedS3):
        def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict[str, Any]:
            self.versions["only"] = {"key": Key, "body": Body, "until": None, "hold": False}
            return {"ETag": "only"}

        def get_object(
            self, *, Bucket: str, Key: str, VersionId: str = "only"
        ) -> dict[str, Any]:
            return super().get_object(Bucket=Bucket, Key=Key, VersionId=VersionId)

    assert not _run(OVERWRITE_CHECK, Unversioned()).passed


def test_backend_ignoring_legal_hold_fails() -> None:
    for name in HOLD_CHECKS:
        assert not _run(name, FakeVersionedS3(enforce_hold=False)).passed, name


LIFECYCLE_CHECK = "test_lifecycle_expiration_silently_skipped_on_locked_object"


def test_lifecycle_check_restores_existing_rules() -> None:
    rules = [{"ID": "mine", "Status": "Enabled", "Filter": {"Prefix": "logs/"}}]
    client = FakeVersionedS3(lifecycle=rules)
    assert _run(LIFECYCLE_CHECK, client).passed
    assert client.lifecycle == rules


def test_lifecycle_check_leaves_no_rule_behind() -> None:
    client = FakeVersionedS3()
    assert _run(LIFECYCLE_CHECK, client).passed
    assert client.lifecycle is None


def test_lifecycle_check_writes_nothing_when_rules_cannot_be_read() -> None:
    class Unreadable(FakeVersionedS3):
        def get_bucket_lifecycle_configuration(self, *, Bucket: str) -> dict[str, Any]:
            raise RuntimeError("AccessDenied")

    client = Unreadable(lifecycle=[{"ID": "mine"}])
    assert not _run(LIFECYCLE_CHECK, client).passed
    assert client.lifecycle == [{"ID": "mine"}]


def test_lifecycle_check_fails_when_restore_fails() -> None:
    class NoRestore(FakeVersionedS3):
        def delete_bucket_lifecycle(self, *, Bucket: str) -> None:
            raise RuntimeError("InternalError")

    record = _run(LIFECYCLE_CHECK, NoRestore())
    assert not record.passed
    assert "restore" in (record.error or "")
