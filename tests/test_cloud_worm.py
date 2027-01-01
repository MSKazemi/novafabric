"""Tests for cloud WORM adapters (S3, Azure, GCS) — all mocked, no live cloud."""

from __future__ import annotations

import hashlib
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from novafabric.storage._azure_worm import AzureWormAdapter
from novafabric.storage._gcs_worm import GCSWormAdapter
from novafabric.storage._s3_worm import S3WormAdapter, WormListingIncompleteError
from novafabric.storage.worm import (
    HASH_CHUNK_BYTES,
    SHA256_METADATA_KEY,
    WormAdapter,
    WormEntry,
)

DATA = b"capsule bytes"
DATA_SHA = hashlib.sha256(DATA).hexdigest()

# ---------------------------------------------------------------------------
# S3 adapter
# ---------------------------------------------------------------------------

def test_s3_put_sets_object_lock() -> None:
    client = MagicMock()
    client.put_object.return_value = {"ETag": '"abc123"', "VersionId": "v1"}
    client.get_object_retention.return_value = {
        "Retention": {
            "Mode": "COMPLIANCE",
            "RetainUntilDate": datetime.now(tz=timezone.utc) + timedelta(days=31),
        }
    }
    adapter = S3WormAdapter(bucket="test-bucket", client=client)
    receipt = adapter.put("cap1", b"data", retention_days=30)
    assert receipt.backend_type == "s3"
    assert receipt.backend_confirmation_token == '"abc123"'
    call_kwargs = client.put_object.call_args.kwargs
    assert call_kwargs["ObjectLockMode"] == "COMPLIANCE"
    assert call_kwargs["Bucket"] == "test-bucket"
    assert call_kwargs["Key"] == "cap1"


def test_s3_lock_sets_legal_hold() -> None:
    client = MagicMock()
    adapter = S3WormAdapter(bucket="test-bucket", client=client)
    adapter.lock("cap1", "hold-001")
    client.put_object_legal_hold.assert_called_once()
    assert client.put_object_legal_hold.call_args.kwargs["LegalHold"]["Status"] == "ON"


def test_s3_get_returns_body() -> None:
    client = MagicMock()
    client.get_object.return_value = {"Body": MagicMock(read=lambda: b"data")}
    adapter = S3WormAdapter(bucket="test-bucket", client=client)
    assert adapter.get("cap1") == b"data"


def test_s3_put_stores_the_content_sha256_as_metadata() -> None:
    client = MagicMock()
    client.put_object.return_value = {"ETag": '"e"', "VersionId": "v1"}
    client.get_object_retention.return_value = {
        "Retention": {
            "Mode": "COMPLIANCE",
            "RetainUntilDate": datetime.now(tz=timezone.utc) + timedelta(days=2),
        }
    }
    S3WormAdapter(bucket="b", client=client).put("cap1", DATA, retention_days=1)
    assert client.put_object.call_args.kwargs["Metadata"] == {SHA256_METADATA_KEY: DATA_SHA}


def _s3_client(metadata: dict[str, str] | None, body: bytes = DATA) -> MagicMock:
    client = MagicMock()
    client.head_object.return_value = {} if metadata is None else {"Metadata": metadata}
    client.get_object.return_value = {"Body": io.BytesIO(body)}
    return client


def test_s3_verify_integrity_ok_only_when_the_digest_matches() -> None:
    """Existence alone used to be ``ok``: now the content is hashed and compared."""
    client = _s3_client({SHA256_METADATA_KEY: DATA_SHA})
    result = S3WormAdapter(bucket="b", client=client).verify_integrity("cap1")
    assert (result.ok, result.status) == (True, "ok")
    client.get_object.assert_called_once_with(Bucket="b", Key="cap1")


def test_s3_verify_integrity_mismatch_is_a_failure() -> None:
    client = _s3_client({SHA256_METADATA_KEY: DATA_SHA}, body=b"tampered")
    result = S3WormAdapter(bucket="b", client=client).verify_integrity("cap1")
    assert (result.ok, result.status) == (False, "mismatch")
    assert "mismatch" in result.error


def test_s3_verify_integrity_without_metadata_is_unverified_not_ok() -> None:
    client = _s3_client(None)
    result = S3WormAdapter(bucket="b", client=client).verify_integrity("cap1")
    assert (result.ok, result.status) == (False, "unverified")
    client.get_object.assert_not_called()


def test_s3_verify_integrity_streams_in_bounded_chunks() -> None:
    body = MagicMock()
    chunks = [b"x" * HASH_CHUNK_BYTES, b"y", b""]
    body.read.side_effect = chunks
    client = _s3_client({SHA256_METADATA_KEY: hashlib.sha256(b"".join(chunks)).hexdigest()})
    client.get_object.return_value = {"Body": body}
    result = S3WormAdapter(bucket="b", client=client).verify_integrity("cap1")
    assert result.ok
    assert all(c.args == (HASH_CHUNK_BYTES,) for c in body.read.call_args_list)
    body.close.assert_called_once()


def test_s3_verify_integrity_fail() -> None:
    client = MagicMock()
    client.head_object.side_effect = Exception("NoSuchKey")
    adapter = S3WormAdapter(bucket="b", client=client)
    result = adapter.verify_integrity("cap1")
    assert not result.ok
    assert result.status == "error"
    assert "NoSuchKey" in result.error


def test_s3_list_returns_entries() -> None:
    client = MagicMock()
    locked_until = datetime.now(tz=timezone.utc) + timedelta(days=30)
    client.list_objects_v2.return_value = {
        "Contents": [{"Key": "cap1", "Size": 42}]
    }
    client.get_object_retention.return_value = {
        "Retention": {"RetainUntilDate": locked_until}
    }
    adapter = S3WormAdapter(bucket="b", client=client)
    entries = adapter.list()
    assert len(entries) == 1
    assert entries[0].capsule_id == "cap1"
    assert entries[0].size_bytes == 42


def _paged_client(pages: list[dict[str, object]]) -> MagicMock:
    """A fake S3 client whose ListObjectsV2 serves *pages* in order."""
    client = MagicMock()
    client.list_objects_v2.side_effect = pages
    client.get_object_retention.return_value = {
        "Retention": {"RetainUntilDate": datetime.now(tz=timezone.utc) + timedelta(days=30)}
    }
    return client


def test_s3_list_follows_every_page() -> None:
    """One ListObjectsV2 call returns at most 1,000 keys; the rest were dropped."""
    first = [{"Key": f"cap{i:04d}", "Size": 1} for i in range(1000)]
    client = _paged_client(
        [
            {"Contents": first, "IsTruncated": True, "NextContinuationToken": "t1"},
            {"Contents": [{"Key": "cap1000", "Size": 7}], "IsTruncated": False},
        ]
    )
    adapter = S3WormAdapter(bucket="b", client=client)
    entries = adapter.list(prefix="cap")
    assert len(entries) == 1001
    assert entries[-1].capsule_id == "cap1000"
    assert entries[-1].size_bytes == 7
    calls = client.list_objects_v2.call_args_list
    assert len(calls) == 2
    assert "ContinuationToken" not in calls[0].kwargs
    assert calls[1].kwargs["ContinuationToken"] == "t1"
    assert calls[1].kwargs["Prefix"] == "cap"


def test_s3_list_empty_bucket_is_one_call() -> None:
    client = _paged_client([{"KeyCount": 0, "IsTruncated": False}])
    adapter = S3WormAdapter(bucket="b", client=client)
    assert adapter.list() == []
    assert client.list_objects_v2.call_count == 1


def test_s3_list_truncated_without_token_raises() -> None:
    client = _paged_client([{"Contents": [{"Key": "cap1", "Size": 1}], "IsTruncated": True}])
    adapter = S3WormAdapter(bucket="b", client=client)
    with pytest.raises(WormListingIncompleteError, match="gave no continuation token"):
        adapter.list()


def test_s3_list_repeated_token_raises_instead_of_looping() -> None:
    page = {"Contents": [{"Key": "cap1", "Size": 1}], "IsTruncated": True,
            "NextContinuationToken": "same"}
    client = _paged_client([page, page, page])
    adapter = S3WormAdapter(bucket="b", client=client)
    with pytest.raises(WormListingIncompleteError, match="repeated its continuation token"):
        adapter.list()
    assert client.list_objects_v2.call_count == 2


def test_s3_implements_protocol() -> None:
    client = MagicMock()
    adapter = S3WormAdapter(bucket="b", client=client)
    assert isinstance(adapter, WormAdapter)


# ---------------------------------------------------------------------------
# Azure adapter
# ---------------------------------------------------------------------------

def test_azure_put_uploads_blob() -> None:
    container = MagicMock()
    blob_client = MagicMock()
    blob_client.upload_blob.return_value = {"version_id": "ver1", "etag": "etag1"}
    container.get_blob_client.return_value = blob_client
    adapter = AzureWormAdapter(container_client=container)
    receipt = adapter.put("cap1", b"data", retention_days=30)
    assert receipt.backend_type == "azure"
    blob_client.upload_blob.assert_called_once_with(
        b"data",
        overwrite=False,
        metadata={SHA256_METADATA_KEY: hashlib.sha256(b"data").hexdigest()},
    )


def test_azure_put_token_falls_back_to_etag() -> None:
    container = MagicMock()
    blob_client = MagicMock()
    blob_client.upload_blob.return_value = {"etag": "etag-only"}
    container.get_blob_client.return_value = blob_client
    adapter = AzureWormAdapter(container_client=container)
    receipt = adapter.put("cap1", b"data", retention_days=7)
    assert receipt.backend_confirmation_token == "etag-only"


def _azure_put(properties: object) -> tuple[MagicMock, AzureWormAdapter]:
    container = MagicMock()
    blob_client = container.get_blob_client.return_value
    blob_client.upload_blob.return_value = {"version_id": None, "etag": "etag1"}
    if isinstance(properties, Exception):
        blob_client.get_blob_properties.side_effect = properties
    else:
        blob_client.get_blob_properties.return_value = properties
    return blob_client, AzureWormAdapter(container_client=container)


def _immutability(mode: str | None, expiry: datetime | None) -> SimpleNamespace:
    return SimpleNamespace(
        immutability_policy=SimpleNamespace(policy_mode=mode, expiry_time=expiry)
    )


@pytest.mark.parametrize(
    "properties",
    [
        SimpleNamespace(immutability_policy=None),
        _immutability(None, None),
        _immutability("unlocked", datetime(2099, 1, 1, tzinfo=timezone.utc)),
        _immutability("locked", None),
        RuntimeError("read failed"),
    ],
    ids=["no-policy", "empty-policy", "unlocked", "no-expiry", "read-failed"],
)
def test_azure_put_claims_no_lock_it_did_not_read(properties: object) -> None:
    _, adapter = _azure_put(properties)
    receipt = adapter.put("cap1", b"data", retention_days=30)
    assert receipt.locked_until is None
    # Without blob versioning the SDK answers "version_id": None.
    assert receipt.backend_confirmation_token == "etag1"


def test_azure_put_reports_the_expiry_the_blob_holds() -> None:
    # Shorter than requested: the receipt states what is there, not what was asked for.
    blob_client, adapter = _azure_put(_immutability("Locked", datetime(2099, 1, 1)))
    receipt = adapter.put("cap1", b"data", retention_days=36500)
    assert receipt.locked_until == datetime(2099, 1, 1, tzinfo=timezone.utc)
    blob_client.get_blob_properties.assert_called_once_with()


def test_azure_lock_sets_legal_hold() -> None:
    container = MagicMock()
    blob_client = MagicMock()
    container.get_blob_client.return_value = blob_client
    adapter = AzureWormAdapter(container_client=container)
    adapter.lock("cap1", "hold-001")
    blob_client.set_legal_hold.assert_called_once_with(True)


def test_azure_get_returns_bytes() -> None:
    container = MagicMock()
    blob_client = MagicMock()
    blob_client.download_blob.return_value.readall.return_value = b"blob-data"
    container.get_blob_client.return_value = blob_client
    adapter = AzureWormAdapter(container_client=container)
    assert adapter.get("cap1") == b"blob-data"


def _azure(metadata: dict[str, str] | None, chunks: list[bytes]) -> tuple[MagicMock, MagicMock]:
    container = MagicMock()
    blob_client = MagicMock()
    blob_client.get_blob_properties.return_value = MagicMock(metadata=metadata)
    blob_client.download_blob.return_value.chunks.return_value = iter(chunks)
    container.get_blob_client.return_value = blob_client
    return container, blob_client


def test_azure_verify_integrity_ok_only_when_the_digest_matches() -> None:
    """Existence alone used to be ``ok``: now the content is hashed and compared."""
    container, _ = _azure({SHA256_METADATA_KEY: DATA_SHA}, [DATA[:5], DATA[5:]])
    result = AzureWormAdapter(container_client=container).verify_integrity("cap1")
    assert (result.ok, result.status) == (True, "ok")


def test_azure_verify_integrity_mismatch_is_a_failure() -> None:
    container, _ = _azure({SHA256_METADATA_KEY: DATA_SHA}, [b"tampered"])
    result = AzureWormAdapter(container_client=container).verify_integrity("cap1")
    assert (result.ok, result.status) == (False, "mismatch")


@pytest.mark.parametrize("metadata", [None, {}, {"other": "x"}], ids=["none", "empty", "other"])
def test_azure_verify_integrity_without_metadata_is_unverified_not_ok(
    metadata: dict[str, str] | None,
) -> None:
    container, blob_client = _azure(metadata, [DATA])
    result = AzureWormAdapter(container_client=container).verify_integrity("cap1")
    assert (result.ok, result.status) == (False, "unverified")
    blob_client.download_blob.assert_not_called()


def test_azure_verify_integrity_fail() -> None:
    container = MagicMock()
    blob_client = MagicMock()
    blob_client.get_blob_properties.side_effect = Exception("BlobNotFound")
    container.get_blob_client.return_value = blob_client
    adapter = AzureWormAdapter(container_client=container)
    result = adapter.verify_integrity("cap1")
    assert not result.ok
    assert result.status == "error"
    assert "BlobNotFound" in result.error


def test_azure_list_reports_locked_until_unknown() -> None:
    """The listing has no per-blob retention date: None, never an invented now+1d."""
    container = MagicMock()
    blob = MagicMock()
    blob.name, blob.size = "cap1", 10
    container.list_blobs.return_value = [blob]
    [entry] = AzureWormAdapter(container_client=container).list()
    assert entry.capsule_id == "cap1"
    assert entry.locked_until is None


def test_azure_implements_protocol() -> None:
    container = MagicMock()
    adapter = AzureWormAdapter(container_client=container)
    assert isinstance(adapter, WormAdapter)


# ---------------------------------------------------------------------------
# GCS adapter
# ---------------------------------------------------------------------------

def test_gcs_put_uploads() -> None:
    bucket = MagicMock()
    blob = MagicMock()
    blob.generation = 12345
    blob.retention_expiration_time = None
    bucket.blob.return_value = blob
    adapter = GCSWormAdapter(bucket=bucket)
    receipt = adapter.put("cap1", b"data", retention_days=30)
    assert receipt.backend_type == "gcs"
    assert receipt.backend_confirmation_token == "12345"
    blob.upload_from_string.assert_called_once_with(
        b"data", checksum="crc32c", if_generation_match=0
    )
    assert blob.metadata == {SHA256_METADATA_KEY: hashlib.sha256(b"data").hexdigest()}


def test_gcs_put_generation_none_falls_back_to_empty_string() -> None:
    bucket = MagicMock()
    blob = MagicMock()
    blob.generation = None
    blob.retention_expiration_time = None
    bucket.blob.return_value = blob
    adapter = GCSWormAdapter(bucket=bucket)
    receipt = adapter.put("cap1", b"data", retention_days=1)
    assert receipt.backend_confirmation_token == ""


def test_gcs_lock_sets_hold() -> None:
    bucket = MagicMock()
    blob = MagicMock()
    bucket.blob.return_value = blob
    adapter = GCSWormAdapter(bucket=bucket)
    adapter.lock("cap1", "hold-001")
    assert blob.temporary_hold is True
    blob.patch.assert_called_once()


def test_gcs_verify_not_found() -> None:
    bucket = MagicMock()
    bucket.get_blob.return_value = None
    adapter = GCSWormAdapter(bucket=bucket)
    result = adapter.verify_integrity("missing")
    assert not result.ok
    assert result.status == "missing"
    assert "not found" in result.error


def _gcs_bucket(metadata: dict[str, str] | None, content: bytes = DATA) -> tuple[MagicMock, MagicMock]:
    bucket = MagicMock()
    blob = MagicMock()
    blob.metadata = metadata

    def download_to_file(sink: object) -> None:
        for i in range(0, len(content), 4):  # several writes, as the SDK streams
            sink.write(content[i : i + 4])  # type: ignore[attr-defined]

    blob.download_to_file.side_effect = download_to_file
    bucket.get_blob.return_value = blob
    return bucket, blob


def test_gcs_verify_ok_only_when_the_digest_matches() -> None:
    """Existence alone used to be ``ok``: now the content is hashed and compared."""
    bucket, _ = _gcs_bucket({SHA256_METADATA_KEY: DATA_SHA})
    result = GCSWormAdapter(bucket=bucket).verify_integrity("cap1")
    assert (result.ok, result.status) == (True, "ok")


def test_gcs_verify_mismatch_is_a_failure() -> None:
    bucket, _ = _gcs_bucket({SHA256_METADATA_KEY: DATA_SHA}, content=b"tampered")
    result = GCSWormAdapter(bucket=bucket).verify_integrity("cap1")
    assert (result.ok, result.status) == (False, "mismatch")


def test_gcs_verify_without_metadata_is_unverified_not_ok() -> None:
    bucket, blob = _gcs_bucket(None)
    result = GCSWormAdapter(bucket=bucket).verify_integrity("cap1")
    assert (result.ok, result.status) == (False, "unverified")
    blob.download_to_file.assert_not_called()


def test_gcs_verify_exception() -> None:
    bucket = MagicMock()
    bucket.get_blob.side_effect = Exception("network error")
    adapter = GCSWormAdapter(bucket=bucket)
    result = adapter.verify_integrity("cap1")
    assert not result.ok
    assert result.status == "error"
    assert "network error" in result.error


def test_gcs_list_reports_locked_until_unknown() -> None:
    bucket = MagicMock()
    blob = MagicMock()
    blob.name, blob.size = "cap1", 5
    bucket.list_blobs.return_value = [blob]
    [entry] = GCSWormAdapter(bucket=bucket).list()
    assert entry.locked_until is None


def test_a_local_lock_without_a_date_refuses_instead_of_unlocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WormEntry.locked_until may now be None: the deletion gate reads it as unknown."""
    from novafabric.retention import worm_state

    monkeypatch.setattr(
        worm_state,
        "read_worm_entries",
        lambda _path, **_: [WormEntry(capsule_id="cap1", locked_until=None, size_bytes=0)],
    )
    with pytest.raises(worm_state.WormStateUnavailableError, match="no retention date"):
        worm_state.read_worm_locks([], required=[tmp_path / "worm.db"])


def test_gcs_list_returns_entries() -> None:
    bucket = MagicMock()
    b1, b2 = MagicMock(), MagicMock()
    b1.name, b1.size = "cap1", 100
    b2.name, b2.size = "cap2", 200
    bucket.list_blobs.return_value = [b1, b2]
    adapter = GCSWormAdapter(bucket=bucket)
    entries = adapter.list()
    assert len(entries) == 2
    assert {e.capsule_id for e in entries} == {"cap1", "cap2"}


def test_gcs_implements_protocol() -> None:
    bucket = MagicMock()
    adapter = GCSWormAdapter(bucket=bucket)
    assert isinstance(adapter, WormAdapter)
