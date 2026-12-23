"""An existing ``novaseal.json`` is reused only if it is a seal of this capsule."""

from __future__ import annotations

import json

import pytest

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import compute_sha256, derive_novaseal_key
from novafabric.object_capsule_store.client import ObjectCapsuleStore
from novafabric.object_capsule_store.exceptions import CapsuleIntegrityError
from novafabric.object_capsule_store.local_wal import LocalWal
from novafabric.object_capsule_store.models import ReceiptStatus
from novafabric.object_capsule_store.novaseal_client import (
    NovaSealDisabledClient,
    NovaSealLeaf,
)

_CONTENT = b"capsule payload"
_SHA = compute_sha256(_CONTENT)
_KEY = derive_novaseal_key("t", _SHA)


class _Signer:
    def __init__(self) -> None:
        self.calls = 0

    def sign(self, capsule_sha256: str) -> NovaSealLeaf:
        self.calls += 1
        return NovaSealLeaf(
            leaf_hash=f"leaf-{self.calls}",
            signed_at="2026-07-14T00:00:00Z",
            dsse_envelope_bytes=b"{}",
        )


_BAD = {
    "truncated": b'{"capsule_sha256": "',
    "not-an-object": b"[]",
    "other-capsule": json.dumps(
        {"capsule_sha256": "0" * 64, "leaf_hash": "l", "signed_at": "s", "dsse_envelope": "{}"}
    ).encode(),
    "no-envelope": json.dumps(
        {"capsule_sha256": _SHA, "leaf_hash": "l", "signed_at": "s"}
    ).encode(),
}


@pytest.mark.parametrize("sibling", list(_BAD.values()), ids=list(_BAD))
def test_put_refuses_a_sibling_that_is_not_this_capsules_seal(sibling: bytes) -> None:
    adapter = InMemoryWormAdapter()
    adapter._store[_KEY] = sibling
    signer = _Signer()
    wal = LocalWal(":memory:")
    store = ObjectCapsuleStore(adapter, signer, wal)  # type: ignore[arg-type]

    with pytest.raises(CapsuleIntegrityError):
        store.put_capsule("t", "r", _CONTENT)

    assert store.list_capsules("t", "r") == []
    assert signer.calls == 0
    assert adapter._store[_KEY] == sibling
    wal.close()


def test_drain_refuses_a_bad_sibling() -> None:
    adapter = InMemoryWormAdapter()
    wal = LocalWal(":memory:")
    down = ObjectCapsuleStore(adapter, NovaSealDisabledClient(), wal)  # type: ignore[arg-type]
    down.put_capsule("t", "r", _CONTENT)
    adapter._store[_KEY] = _BAD["other-capsule"]
    signer = _Signer()
    store = ObjectCapsuleStore(adapter, signer, wal)  # type: ignore[arg-type]

    assert store.drain_wal() == 0
    assert store.list_capsules("t", "r") == []
    assert signer.calls == 0
    wal.close()


def test_a_second_put_reuses_the_seal_the_first_one_wrote() -> None:
    adapter = InMemoryWormAdapter()
    wal = LocalWal(":memory:")
    store = ObjectCapsuleStore(adapter, _Signer(), wal)  # type: ignore[arg-type]
    store.put_capsule("t", "r", _CONTENT)
    first = adapter._store[_KEY]

    receipt = store.put_capsule("t", "r2", _CONTENT)

    assert receipt.status == ReceiptStatus.OK
    assert adapter._store[_KEY] == first
    wal.close()
