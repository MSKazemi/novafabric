"""A WAL row is committed only if the uploaded object still holds its bytes."""

from __future__ import annotations

import pytest

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.client import ObjectCapsuleStore
from novafabric.object_capsule_store.local_wal import LocalWal
from novafabric.object_capsule_store.novaseal_client import (
    NovaSealDisabledClient,
    NovaSealLeaf,
)


class _Signer:
    def __init__(self) -> None:
        self.calls = 0

    def sign(self, capsule_sha256: str) -> NovaSealLeaf:
        self.calls += 1
        return NovaSealLeaf(
            leaf_hash="leaf", signed_at="2026-07-14T00:00:00Z", dsse_envelope_bytes=b"{}"
        )


@pytest.mark.parametrize("damage", ["truncated", "missing"])
def test_drain_refuses_damaged_object_and_commits_intact_one(damage: str) -> None:
    adapter = InMemoryWormAdapter()
    wal = LocalWal(":memory:")
    down = ObjectCapsuleStore(adapter, NovaSealDisabledClient(), wal)  # type: ignore[arg-type]
    bad = down.put_capsule("t", "r", b"first payload")
    good = down.put_capsule("t", "r", b"second payload")
    if damage == "truncated":
        adapter._store[bad.capsule_uri] = b"first"
    else:
        del adapter._store[bad.capsule_uri]

    signer = _Signer()
    store = ObjectCapsuleStore(adapter, signer, wal)  # type: ignore[arg-type]

    assert store.drain_wal() == 1
    assert store.list_capsules("t", "r") == [good.capsule_uri]
    assert signer.calls == 1
    assert store.pending_signature_count() == 1
    wal.close()
