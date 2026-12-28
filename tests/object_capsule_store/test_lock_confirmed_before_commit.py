"""Nothing is committed for an object whose retention lock is not confirmed.

A put whose lock cannot be confirmed can leave the object in the store. The retry
found it, checked only its bytes, skipped the upload and the lock read-back, and
committed it with an OK receipt. An adapter that reports ``lock_verified=False``
instead of raising went unnoticed, because the put result was discarded.

All fakes, no network.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import compute_sha256, derive_key, derive_novaseal_key
from novafabric.object_capsule_store.client import ObjectCapsuleStore
from novafabric.object_capsule_store.encryption_wrapper import EncryptingAdapter
from novafabric.object_capsule_store.exceptions import WormPolicyViolation
from novafabric.object_capsule_store.jurisdiction_router import JurisdictionRoutingAdapter
from novafabric.object_capsule_store.local_wal import LocalWal
from novafabric.object_capsule_store.models import ReceiptStatus
from novafabric.object_capsule_store.novaseal_client import (
    NovaSealDisabledClient,
    NovaSealLeaf,
)
from novafabric.object_capsule_store.worm.azure import AzureWormAdapter
from novafabric.object_capsule_store.worm.base import WormPutResult, lock_covers
from novafabric.object_capsule_store.worm.gcs import GcsWormAdapter
from novafabric.object_capsule_store.worm.s3 import S3WormAdapter
from novafabric.trust.novaseal.signing_backend import MockKmsBackend

_CONTENT = b"capsule payload"
_SHA = compute_sha256(_CONTENT)
_KEY = derive_key("acme", _SHA)
_SEAL_KEY = derive_novaseal_key("acme", _SHA)
_DAYS = 30


class _Signer:
    def __init__(self) -> None:
        self.calls = 0

    def sign(self, capsule_sha256: str) -> NovaSealLeaf:
        self.calls += 1
        return NovaSealLeaf(
            leaf_hash="leaf", signed_at="2026-07-14T00:00:00Z", dsse_envelope_bytes=b"{}"
        )


class _Locking(InMemoryWormAdapter):
    """Stores every put; the keys in ``unlocked`` never get a lock.

    A put of such a key either raises after storing it, as the S3 adapter can, or
    reports ``lock_verified=False``, as the Azure adapter does.
    """

    def __init__(self, *unlocked: str, raises: bool = False) -> None:
        super().__init__()
        self.unlocked = set(unlocked)
        self.raises = raises

    def put_object(
        self,
        key: str,
        data: bytes,
        sha256_hex: str,
        retention_days: int,
        content_type: str = "application/octet-stream",
    ) -> WormPutResult:
        result = super().put_object(key, data, sha256_hex, retention_days, content_type)
        if key not in self.unlocked:
            result.lock_verified = True
            return result
        if self.raises:
            raise WormPolicyViolation(f"could not read back the lock of {key}")
        return WormPutResult(
            key=key, confirmation_token="t", locked_until_ms=None, lock_verified=False
        )

    def confirm_lock(self, key: str, retention_days: int) -> bool:
        return key not in self.unlocked


def _store(adapter: Any, signer: Any, wal: LocalWal) -> ObjectCapsuleStore:
    return ObjectCapsuleStore(adapter, signer, wal, retention_days=_DAYS)


# ---------------------------------------------------------------------------
# put_capsule
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raises", [True, False], ids=["adapter-raises", "adapter-reports"])
@pytest.mark.parametrize("unlocked", [_KEY, _SEAL_KEY], ids=["capsule", "seal"])
def test_neither_the_put_nor_its_retry_commits_an_unlocked_object(
    mem_wal: LocalWal, unlocked: str, raises: bool
) -> None:
    adapter = _Locking(unlocked, raises=raises)
    store = _store(adapter, _Signer(), mem_wal)

    for _attempt in range(2):
        with pytest.raises(WormPolicyViolation):
            store.put_capsule("acme", "run-1", _CONTENT)

        assert store.list_capsules("acme", "run-1") == []
        assert adapter.object_exists(unlocked)  # nothing is removed by the store


def test_an_unlocked_existing_capsule_is_not_signed(mem_wal: LocalWal) -> None:
    adapter = _Locking(_KEY)
    adapter._store[_KEY] = _CONTENT
    signer = _Signer()

    with pytest.raises(WormPolicyViolation):
        _store(adapter, signer, mem_wal).put_capsule("acme", "run-1", _CONTENT)

    assert signer.calls == 0


def test_an_unlocked_existing_capsule_is_not_queued(mem_wal: LocalWal) -> None:
    adapter = _Locking(_KEY)
    adapter._store[_KEY] = _CONTENT

    with pytest.raises(WormPolicyViolation):
        _store(adapter, NovaSealDisabledClient(), mem_wal).put_capsule("acme", "run-1", _CONTENT)

    assert mem_wal.total_count() == 0


def test_locked_existing_objects_are_reused(mem_wal: LocalWal) -> None:
    store = _store(_Locking(), _Signer(), mem_wal)
    store.put_capsule("acme", "run-1", _CONTENT)

    receipt = store.put_capsule("acme", "run-2", _CONTENT)

    assert receipt.status is ReceiptStatus.OK
    assert store.list_capsules("acme", "run-2") == [_KEY]


def test_an_adapter_that_reports_no_locks_reuses_as_before(mem_wal: LocalWal) -> None:
    adapter = InMemoryWormAdapter()
    assert adapter.confirm_lock(_KEY, _DAYS) is None
    store = _store(adapter, _Signer(), mem_wal)
    store.put_capsule("acme", "run-1", _CONTENT)

    assert store.put_capsule("acme", "run-2", _CONTENT).status is ReceiptStatus.OK


# ---------------------------------------------------------------------------
# WAL drain
# ---------------------------------------------------------------------------


def test_a_drain_leaves_an_unlocked_capsule_pending_and_unsigned(mem_wal: LocalWal) -> None:
    adapter = _Locking()
    _store(adapter, NovaSealDisabledClient(), mem_wal).put_capsule("acme", "run-1", _CONTENT)
    adapter.unlocked.add(_KEY)
    signer = _Signer()
    store = _store(adapter, signer, mem_wal)

    assert store.drain_wal() == 0
    assert signer.calls == 0
    assert store.list_capsules("acme", "run-1") == []
    assert store.pending_signature_count() == 1
    assert store.dead_lettered_count() == 0


def test_a_drain_does_not_commit_an_unlocked_seal(mem_wal: LocalWal) -> None:
    adapter = _Locking(_SEAL_KEY)
    _store(adapter, NovaSealDisabledClient(), mem_wal).put_capsule("acme", "run-1", _CONTENT)
    store = _store(adapter, _Signer(), mem_wal)

    # The first drain uploads the seal, the second finds it there.
    assert store.drain_wal() == 0
    assert store.drain_wal() == 0
    assert store.list_capsules("acme", "run-1") == []
    assert store.pending_signature_count() == 1


# ---------------------------------------------------------------------------
# What each adapter confirms
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(tz=timezone.utc)


@pytest.mark.parametrize(
    ("stored_days_ago", "locked_for_days", "covered"),
    [
        (0, _DAYS, True),
        (10, _DAYS, True),  # an earlier put: the lock runs from then, not from now
        (10, _DAYS + 100, True),
        (0, _DAYS - 1, False),  # shorter than asked
        (_DAYS + 1, _DAYS, False),  # expired
    ],
)
def test_lock_covers(stored_days_ago: int, locked_for_days: int, covered: bool) -> None:
    stored_at = _now() - timedelta(days=stored_days_ago)
    until = stored_at + timedelta(days=locked_for_days)

    assert lock_covers(until, stored_at, _DAYS) is covered
    assert lock_covers(until.replace(tzinfo=None), stored_at, _DAYS) is covered


class _ApiError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _S3:
    """One stored object. There is no ``delete_object``: confirming never removes."""

    def __init__(
        self,
        mode: str = "COMPLIANCE",
        days: int = _DAYS,
        error: Exception | None = None,
        version_id: str | None = "v1",
    ) -> None:
        self.stored_at = _now()
        self.retention = {"Mode": mode, "RetainUntilDate": self.stored_at + timedelta(days=days)}
        self.error = error
        self.version_id = version_id
        self.reads: list[dict[str, Any]] = []

    def head_object(self, **request: Any) -> dict[str, Any]:
        head: dict[str, Any] = {"LastModified": self.stored_at}
        if self.version_id is not None:
            head["VersionId"] = self.version_id
        return head

    def get_object_retention(self, **request: Any) -> dict[str, Any]:
        self.reads.append(request)
        if self.error is not None:
            raise self.error
        return {"Retention": self.retention}


def _s3_confirms(client: _S3) -> bool:
    return S3WormAdapter(bucket="b", client=client).confirm_lock("k", _DAYS)


def test_s3_confirms_the_lock_of_the_current_version() -> None:
    client = _S3()

    assert _s3_confirms(client) is True
    assert client.reads == [{"Bucket": "b", "Key": "k", "VersionId": "v1"}]


@pytest.mark.parametrize(
    "client",
    [
        _S3(mode="GOVERNANCE"),
        _S3(days=1),
        _S3(version_id=None),
        _S3(error=_ApiError("NoSuchObjectLockConfiguration")),
    ],
    ids=["weaker-mode", "too-short", "no-version", "no-lock"],
)
def test_s3_does_not_confirm(client: _S3) -> None:
    assert _s3_confirms(client) is False


def test_s3_a_failed_read_is_raised_not_answered() -> None:
    with pytest.raises(_ApiError):
        _s3_confirms(_S3(error=_ApiError("SlowDown")))


@pytest.mark.parametrize(
    ("mode", "days", "confirmed"),
    [("Locked", _DAYS, True), ("Unlocked", _DAYS, False), (None, 0, False), ("Locked", 1, False)],
)
def test_gcs_confirms_only_a_locked_long_enough_retention(
    mode: str | None, days: int, confirmed: bool
) -> None:
    stored_at = _now()
    blob = SimpleNamespace(
        reload=lambda: None,
        time_created=stored_at,
        retention=SimpleNamespace(
            mode=mode,
            retain_until_time=None if mode is None else stored_at + timedelta(days=days),
        ),
    )
    client = SimpleNamespace(bucket=lambda name: SimpleNamespace(blob=lambda key: blob))

    assert GcsWormAdapter("b", client=client).confirm_lock("k", _DAYS) is confirmed


@pytest.mark.parametrize(
    ("mode", "days", "confirmed"),
    [("Locked", _DAYS, True), ("Unlocked", _DAYS, False), (None, _DAYS, False), ("Locked", 1, False)],
)
def test_azure_confirms_only_a_locked_long_enough_policy(
    mode: str | None, days: int, confirmed: bool
) -> None:
    stored_at = _now()
    props = SimpleNamespace(
        creation_time=stored_at,
        immutability_policy=SimpleNamespace(
            policy_mode=mode, expiry_time=stored_at + timedelta(days=days)
        ),
    )
    blob = SimpleNamespace(get_blob_properties=lambda: props)
    client = SimpleNamespace(get_blob_client=lambda key: blob)

    assert AzureWormAdapter("c", client=client).confirm_lock("k", _DAYS) is confirmed


# ---------------------------------------------------------------------------
# Azure: retention enforced by a container-level policy
# ---------------------------------------------------------------------------


class _AzureContainerClient:
    """An in-memory ``ContainerClient``. Every blob shows the policy set on the fake."""

    def __init__(
        self, mode: str | None = None, days: int | None = None, error: Exception | None = None
    ) -> None:
        self.blobs: dict[str, bytes] = {}
        self.mode = mode
        self.days = days
        self.error = error

    def props(self) -> SimpleNamespace:
        if self.error is not None:
            raise self.error
        expiry = None if self.days is None else _now() + timedelta(days=self.days)
        return SimpleNamespace(
            creation_time=_now(),
            immutability_policy=SimpleNamespace(policy_mode=self.mode, expiry_time=expiry),
        )

    def get_blob_client(self, key: str) -> SimpleNamespace:
        def upload_blob(data: bytes, **kwargs: Any) -> dict[str, Any]:
            if key in self.blobs and not kwargs.get("overwrite", False):
                raise RuntimeError("ErrorCode:BlobAlreadyExists")
            self.blobs[key] = data
            return {"version_id": "v1"}

        return SimpleNamespace(
            upload_blob=upload_blob,
            get_blob_properties=self.props,
            exists=lambda: key in self.blobs,
            download_blob=lambda: SimpleNamespace(readall=lambda: self.blobs[key]),
        )

    def list_blobs(self, name_starts_with: str) -> list[SimpleNamespace]:
        return [SimpleNamespace(name=k) for k in self.blobs if k.startswith(name_starts_with)]


def _azure(container: _AzureContainerClient, flag: bool) -> AzureWormAdapter:
    return AzureWormAdapter("c", client=container, container_policy_retention=flag)


def test_azure_container_policy_is_refused_by_default_and_names_the_flag(
    mem_wal: LocalWal,
) -> None:
    pytest.importorskip("azure.storage.blob")
    store = _store(_azure(_AzureContainerClient(), flag=False), _Signer(), mem_wal)

    for _attempt in range(2):
        with pytest.raises(WormPolicyViolation, match="container_policy_retention=True"):
            store.put_capsule("acme", "run-1", _CONTENT)

    assert store.list_capsules("acme", "run-1") == []


def test_azure_container_policy_opt_in_commits_and_says_not_verified(
    mem_wal: LocalWal, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("azure.storage.blob")
    adapter = _azure(_AzureContainerClient(), flag=True)
    store = _store(adapter, _Signer(), mem_wal)

    with caplog.at_level("WARNING"):
        first = store.put_capsule("acme", "run-1", _CONTENT)
        reused = store.put_capsule("acme", "run-2", _CONTENT)
    result = adapter.put_object("other", b"x", compute_sha256(b"x"), _DAYS)

    assert first.status is ReceiptStatus.OK
    assert reused.status is ReceiptStatus.OK
    assert result.lock_verified is False
    assert result.accepted_unverified is True
    assert result.locked_until_ms is None
    assert adapter.confirm_lock(_KEY, _DAYS) is None
    assert f"the lock of {_KEY} was NOT verified per object" in caplog.text


@pytest.mark.parametrize(
    ("mode", "days"),
    [
        ("Locked", 1),
        ("Locked", -1),
        ("Unlocked", _DAYS + 1),
        ("Mutable", _DAYS + 1),
        ("Locked", None),
    ],
    ids=["short", "expired", "unlocked", "mutable-with-expiry", "no-expiry"],
)
def test_azure_opt_in_still_refuses_a_bad_blob_policy(mode: str, days: int | None) -> None:
    pytest.importorskip("azure.storage.blob")
    adapter = _azure(_AzureContainerClient(mode, days), flag=True)

    result = adapter.put_object("k", b"x", compute_sha256(b"x"), _DAYS)

    assert result.lock_verified is False
    assert result.accepted_unverified is False
    assert adapter.confirm_lock("k", _DAYS) is False


@pytest.mark.parametrize("mode", [None, "Mutable"])
def test_azure_opt_in_accepts_a_blob_with_no_lock_of_its_own(mode: str | None) -> None:
    adapter = _azure(_AzureContainerClient(mode), flag=True)

    assert adapter.confirm_lock("k", _DAYS) is None
    assert _azure(_AzureContainerClient(mode), flag=False).confirm_lock("k", _DAYS) is False


def test_azure_opt_in_still_refuses_a_failed_read() -> None:
    pytest.importorskip("azure.storage.blob")
    adapter = _azure(_AzureContainerClient(error=RuntimeError("denied")), flag=True)

    result = adapter.put_object("k", b"x", compute_sha256(b"x"), _DAYS)

    assert result.accepted_unverified is False
    with pytest.raises(RuntimeError):
        adapter.confirm_lock("k", _DAYS)


@pytest.mark.parametrize("unlocked", [(), (_KEY,)], ids=["locked", "unlocked"])
def test_wrapping_adapters_pass_the_question_on(unlocked: tuple[str, ...]) -> None:
    inner = _Locking(*unlocked)
    wrappers = [
        EncryptingAdapter(inner, MockKmsBackend()),
        JurisdictionRoutingAdapter({"eu": inner}, {"acme": "eu"}),
    ]

    for wrapper in wrappers:
        assert wrapper.confirm_lock(_KEY, _DAYS) is (not unlocked)


def test_a_drain_does_not_download_an_unlocked_capsule(
    mem_wal: LocalWal, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = _Locking()
    _store(adapter, NovaSealDisabledClient(), mem_wal).put_capsule("acme", "run-1", _CONTENT)
    adapter.unlocked.add(_KEY)
    read: list[str] = []
    real = adapter.get_object
    monkeypatch.setattr(adapter, "get_object", lambda key: read.append(key) or real(key))

    assert _store(adapter, _Signer(), mem_wal).drain_wal() == 0

    assert read == []
