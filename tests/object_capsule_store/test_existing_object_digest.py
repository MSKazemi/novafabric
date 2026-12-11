"""``put_capsule`` reuses an existing data object only when its bytes match.

The data key is derived from the SHA-256, so step 2 skipped the upload whenever
something already sat at that key. Nothing checked what it was: a different
object there got a chain commit pinning the new digest and an OK receipt, and
every later read failed the pin -- the capsule was never stored.
"""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import canonical_header, compute_sha256, derive_key
from novafabric.object_capsule_store.client import ObjectCapsuleStore
from novafabric.object_capsule_store.exceptions import CapsuleIntegrityError
from novafabric.object_capsule_store.local_wal import LocalWal
from novafabric.object_capsule_store.models import ReceiptStatus
from novafabric.object_capsule_store.novaseal_client import NovaSealClient
from novafabric.object_capsule_store.worm.s3 import S3WormAdapter

TENANT, RUN = "acme", "run-1"
PAYLOAD = b"capsule payload " * 64


def _plant(adapter: InMemoryWormAdapter, key: str, raw: bytes) -> None:
    adapter.put_object(key, raw, compute_sha256(raw), retention_days=1)


def _chain_keys(adapter: InMemoryWormAdapter) -> list[str]:
    return [k for k in adapter.all_keys() if k.startswith("_capsule_log/")]


class _CountingAdapter(InMemoryWormAdapter):
    """Records full reads and chunked reads separately."""

    def __init__(self) -> None:
        super().__init__()
        self.chunk_reads = 0

    def iter_object_chunks(self, key: str, chunk_size: int = 1 << 20) -> Iterator[bytes]:
        self.chunk_reads += 1
        yield from super().iter_object_chunks(key, chunk_size=7)


def test_missing_object_is_uploaded(store: ObjectCapsuleStore, mem_adapter: InMemoryWormAdapter) -> None:
    receipt = store.put_capsule(tenant=TENANT, run_id=RUN, content_bytes=PAYLOAD)
    assert receipt.status is ReceiptStatus.OK
    assert mem_adapter.get_object(receipt.capsule_uri) == PAYLOAD
    assert store.get_capsule(TENANT, RUN, receipt.capsule_uri) == PAYLOAD


def test_matching_existing_object_is_reused(
    store: ObjectCapsuleStore, mem_adapter: InMemoryWormAdapter
) -> None:
    key = derive_key(TENANT, compute_sha256(PAYLOAD))
    _plant(mem_adapter, key, PAYLOAD)

    receipt = store.put_capsule(tenant=TENANT, run_id=RUN, content_bytes=PAYLOAD)

    assert receipt.status is ReceiptStatus.OK
    assert receipt.capsule_uri == key
    assert len(_chain_keys(mem_adapter)) == 1
    assert store.get_capsule(TENANT, RUN, key) == PAYLOAD


@pytest.mark.parametrize(
    "planted",
    [b"X" * len(PAYLOAD), PAYLOAD + b"!", PAYLOAD[:-1], b""],
    ids=["same-size-other-bytes", "longer", "shorter", "empty"],
)
def test_different_existing_object_is_refused(
    store: ObjectCapsuleStore, mem_adapter: InMemoryWormAdapter, planted: bytes
) -> None:
    sha256 = compute_sha256(PAYLOAD)
    key = derive_key(TENANT, sha256)
    _plant(mem_adapter, key, planted)

    with pytest.raises(CapsuleIntegrityError) as info:
        store.put_capsule(tenant=TENANT, run_id=RUN, content_bytes=PAYLOAD)

    assert info.value.capsule_uri == key
    assert info.value.expected_sha256 == sha256
    assert key in str(info.value)
    assert _chain_keys(mem_adapter) == []  # no commit, so no receipt and nothing visible
    assert mem_adapter.get_object(key) == planted  # the existing object is left alone


def test_longer_object_stops_hashing_early(
    mock_novaseal_client: NovaSealClient, mem_wal: LocalWal
) -> None:
    adapter = _CountingAdapter()
    store = ObjectCapsuleStore(adapter=adapter, novaseal_client=mock_novaseal_client, wal=mem_wal)
    key = derive_key(TENANT, compute_sha256(PAYLOAD))
    _plant(adapter, key, PAYLOAD + b"tail")

    with pytest.raises(CapsuleIntegrityError) as info:
        store.put_capsule(tenant=TENANT, run_id=RUN, content_bytes=PAYLOAD)

    assert adapter.chunk_reads == 1
    assert info.value.observed_sha256 == f"<object larger than {len(PAYLOAD)} bytes>"


def test_refusal_also_blocks_the_wal_path(
    store_no_seal: ObjectCapsuleStore, mem_adapter: InMemoryWormAdapter, mem_wal: LocalWal
) -> None:
    key = derive_key(TENANT, compute_sha256(PAYLOAD))
    _plant(mem_adapter, key, b"other bytes")

    with pytest.raises(CapsuleIntegrityError):
        store_no_seal.put_capsule(tenant=TENANT, run_id=RUN, content_bytes=PAYLOAD)

    assert mem_wal.total_count() == 0


def test_default_chunking_yields_the_whole_object() -> None:
    adapter = InMemoryWormAdapter()
    _plant(adapter, "k", b"abcdefghij")
    assert list(adapter.iter_object_chunks("k", chunk_size=4)) == [b"abcd", b"efgh", b"ij"]
    _plant(adapter, "empty", b"")
    assert list(adapter.iter_object_chunks("empty")) == []


def test_s3_streams_and_closes_the_body() -> None:
    body = MagicMock()
    body.iter_chunks.return_value = iter([b"ab", b"", b"cd"])
    client = MagicMock()
    client.get_object.return_value = {"Body": body}
    adapter = S3WormAdapter("bucket", client=client)

    assert list(adapter.iter_object_chunks("k", chunk_size=2)) == [b"ab", b"cd"]
    body.iter_chunks.assert_called_once_with(2)
    body.close.assert_called_once_with()
    body.read.assert_not_called()


def test_streamed_hash_with_canonical_header_matches_compute_sha256() -> None:
    # The existing-object check hashes a stream; the pin it compares with is the
    # framed capsule digest. Hashing the raw bytes alone never matched it, so a
    # correct existing object was refused.
    import hashlib

    digest = hashlib.sha256(canonical_header(len(PAYLOAD)))
    for start in range(0, len(PAYLOAD), 7):
        digest.update(PAYLOAD[start : start + 7])
    assert digest.hexdigest() == compute_sha256(PAYLOAD)
    assert hashlib.sha256(PAYLOAD).hexdigest() != compute_sha256(PAYLOAD)
