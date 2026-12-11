"""The GCS adapter accepts the retention mode GCS actually reads back.

GCS spells per-object retention modes ``Locked`` / ``Unlocked`` (the JSON API and
google-cloud-storage's ``Retention.mode`` docstring). The adapter set ``"LOCKED"``
and required ``mode == "LOCKED"`` after ``blob.reload()``. A real bucket reads back
``"Locked"``, so every put against GCS deleted the object it had just locked and
raised ``WormPolicyViolation``. The old tests used a mock that echoed back whatever
was written, so they never saw the server's spelling.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest

from novafabric.object_capsule_store.exceptions import WormPolicyViolation
from novafabric.object_capsule_store.worm.gcs import GcsWormAdapter, _is_locked

_KEY = "capsules/t/abcd/abcd1234/data.zst"
_DATA = b"capsule bytes"
_SHA = hashlib.sha256(_DATA).hexdigest()
_DAYS = 30


def _adapter_reading_back(mode: Any, until_offset: timedelta | None) -> tuple[GcsWormAdapter, Any]:
    """An adapter whose blob's reload() sets what a real GCS server would hold."""
    client = MagicMock()
    blob = MagicMock()
    blob.generation = "17"
    blob.retention = MagicMock()
    blob.retention.mode = None
    blob.retention.retain_until_time = None

    def reload(*_a: object, **_k: object) -> None:
        blob.retention.mode = mode
        blob.retention.retain_until_time = (
            None
            if until_offset is None
            else datetime.now(tz=timezone.utc) + timedelta(days=_DAYS) + until_offset
        )

    blob.reload.side_effect = reload
    client.bucket.return_value.blob.return_value = blob
    return GcsWormAdapter(bucket_name="b", client=client), blob


def test_the_server_spelling_locked_is_accepted() -> None:
    adapter, blob = _adapter_reading_back("Locked", timedelta(seconds=1))

    result = adapter.put_object(_KEY, _DATA, _SHA, _DAYS)

    assert result.confirmation_token == "17"
    blob.delete.assert_not_called()


def test_the_mode_sent_is_the_api_spelling() -> None:
    adapter, blob = _adapter_reading_back("Locked", timedelta(seconds=1))
    sent: list[Any] = []
    original_patch = blob.patch

    def patch(*a: object, **k: object) -> Any:
        sent.append(blob.retention.mode)
        return original_patch(*a, **k)

    blob.patch = patch
    adapter.put_object(_KEY, _DATA, _SHA, _DAYS)
    assert sent == ["Locked"]


@pytest.mark.parametrize("mode", ["Unlocked", None, "", "Lock", 1])
def test_anything_but_locked_is_refused_and_discarded(mode: Any) -> None:
    adapter, blob = _adapter_reading_back(mode, timedelta(seconds=1))

    with pytest.raises(WormPolicyViolation, match="not Locked"):
        adapter.put_object(_KEY, _DATA, _SHA, _DAYS)
    blob.delete.assert_called_once()


def test_locked_but_too_short_is_still_refused() -> None:
    adapter, blob = _adapter_reading_back("Locked", -timedelta(days=1))

    with pytest.raises(WormPolicyViolation):
        adapter.put_object(_KEY, _DATA, _SHA, _DAYS)
    blob.delete.assert_called_once()


def test_locked_without_a_retain_until_time_is_refused() -> None:
    adapter, blob = _adapter_reading_back("Locked", None)

    with pytest.raises(WormPolicyViolation):
        adapter.put_object(_KEY, _DATA, _SHA, _DAYS)
    blob.delete.assert_called_once()


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("Locked", True), ("LOCKED", True), ("locked", True), ("Unlocked", False), (None, False)],
)
def test_is_locked_ignores_case_only(mode: Any, expected: bool) -> None:
    assert _is_locked(mode) is expected
