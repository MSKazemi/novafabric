"""The Azure WORM adapter reports a lock only after reading one back (A65).

``AzureWormAdapter.put_object`` returned ``locked_until_ms = now + retention_days``
for every upload without looking at the blob or its container: a container with
no immutability policy, an unlocked policy, or a shorter one all produced a
confident lock date. The adapter now reads the blob's immutability policy back and
reports a date only for a ``Locked`` policy that holds at least as long as asked;
otherwise ``locked_until_ms`` is ``None`` and ``lock_verified`` is ``False``.

All fakes, no network: no Azure service is contacted.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from novafabric.object_capsule_store.worm.azure import AzureWormAdapter
from novafabric.object_capsule_store.worm.base import WormPutResult

_DATA = b"capsule"
_SHA = hashlib.sha256(_DATA).hexdigest()
_DAYS = 30


class _Blob:
    def __init__(self, props: Any = None, error: Exception | None = None) -> None:
        self.props = props
        self.error = error
        self.property_reads = 0

    def upload_blob(self, data: bytes, **kwargs: Any) -> dict[str, Any]:
        return {"version_id": "v1"}

    def get_blob_properties(self) -> Any:
        self.property_reads += 1
        if self.error is not None:
            raise self.error
        return self.props


class _FakeContainerClient:
    """An in-memory stand-in for ``ContainerClient``; no daemon, no network.

    Not named ``*Container``: tests/docs/test_container_marker_is_complete.py
    reads a call to such a name as starting a testcontainers container.
    """

    def __init__(self, blob: _Blob) -> None:
        self.blob = blob

    def get_blob_client(self, key: str) -> _Blob:
        return self.blob


def _props(mode: Any, expiry: Any) -> SimpleNamespace:
    return SimpleNamespace(
        immutability_policy=SimpleNamespace(policy_mode=mode, expiry_time=expiry)
    )


def _put(blob: _Blob) -> WormPutResult:
    pytest.importorskip("azure.storage.blob")
    adapter = AzureWormAdapter(container_name="c", client=_FakeContainerClient(blob))
    return adapter.put_object("k/data.zst", _DATA, _SHA, retention_days=_DAYS)


def _in(days: float) -> datetime:
    return datetime.now(tz=timezone.utc) + timedelta(days=days)


def test_a_locked_policy_long_enough_is_reported_with_its_own_expiry() -> None:
    expiry = _in(_DAYS + 1)
    result = _put(_Blob(_props("Locked", expiry)))

    assert result.lock_verified is True
    assert result.locked_until_ms == int(expiry.timestamp() * 1000)


@pytest.mark.parametrize("mode", ["locked", "LOCKED"])
def test_the_mode_is_compared_without_case(mode: str) -> None:
    assert _put(_Blob(_props(mode, _in(_DAYS + 1)))).lock_verified is True


@pytest.mark.parametrize(
    ("mode", "expiry"),
    [
        ("Unlocked", "future"),  # an unlocked policy can be shortened or removed
        ("Mutable", "future"),
        (None, None),  # no blob policy (no policy, or a container-level one)
        ("Locked", None),
        ("Locked", "short"),  # locked, but for less than requested
        ("Locked", "not a datetime"),
        (7, "future"),
    ],
)
def test_anything_else_is_unverified_and_carries_no_date(mode: Any, expiry: Any) -> None:
    if expiry == "future":
        expiry = _in(_DAYS + 1)
    elif expiry == "short":
        expiry = _in(1)
    result = _put(_Blob(_props(mode, expiry)))

    assert result.lock_verified is False
    assert result.locked_until_ms is None
    assert result.confirmation_token == "v1"  # the upload itself still succeeded


def test_a_failed_read_back_is_unverified_not_locked(caplog: pytest.LogCaptureFixture) -> None:
    blob = _Blob(error=RuntimeError("AuthorizationPermissionMismatch for secret-account"))

    with caplog.at_level("WARNING"):
        result = _put(blob)

    assert blob.property_reads == 1
    assert result.lock_verified is False
    assert result.locked_until_ms is None
    assert "RuntimeError" in caplog.text
    assert "secret-account" not in caplog.text  # only the exception type is logged


def test_properties_without_an_immutability_policy_are_unverified() -> None:
    result = _put(_Blob(SimpleNamespace()))
    assert result.lock_verified is False
    assert result.locked_until_ms is None


def test_a_naive_expiry_is_read_as_utc() -> None:
    naive = (_in(_DAYS + 1)).replace(tzinfo=None)
    result = _put(_Blob(_props("Locked", naive)))
    assert result.lock_verified is True
    assert result.locked_until_ms == int(naive.replace(tzinfo=timezone.utc).timestamp() * 1000)


def test_apply_identical_reports_each_object_separately() -> None:
    pytest.importorskip("azure.storage.blob")
    locked = _Blob(_props("Locked", _in(_DAYS + 1)))
    unlocked = _Blob(_props("Unlocked", _in(_DAYS + 1)))
    blobs = {"a": locked, "b": unlocked}

    class _Two:
        def get_blob_client(self, key: str) -> _Blob:
            return blobs[key]

    adapter = AzureWormAdapter(container_name="c", client=_Two())
    result_a, result_b = adapter.apply_identical("a", _DATA, _SHA, "b", _DATA, _SHA, _DAYS)
    assert result_a.lock_verified is True
    assert result_b.lock_verified is False
    assert result_b.locked_until_ms is None


def test_other_adapters_default_to_not_reported() -> None:
    assert WormPutResult(key="k", confirmation_token="t", locked_until_ms=1).lock_verified is None
