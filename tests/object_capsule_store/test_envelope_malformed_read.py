"""A stored document with envelope markers but a broken schema is not an envelope.

``EncryptingAdapter._parse_envelope`` matched the five marker fields and the
algorithm tag, then called ``EncryptedBlob.model_validate`` unguarded. A document
that carried the markers but failed the schema (no ``wrapped_dek_b64``, an unknown
``envelope_version``, a field of the wrong type) escaped ``get_object`` as a bare
pydantic ``ValidationError`` -- not one of the documented, named errors -- and
aborted ``build_legacy_inventory`` for the whole store. Such a document is now
treated as a non-envelope object, so the plaintext policy decides: refused by
default, admitted only by the legacy opt-in or a digest pin.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import compute_sha256
from novafabric.object_capsule_store.encryption_wrapper import (
    EncryptingAdapter,
    PlaintextObjectRefusedError,
)
from novafabric.object_capsule_store.legacy_inventory import (
    LegacyInventory,
    build_legacy_inventory,
)
from novafabric.trust.novaseal.signing_backend import MockKmsBackend

KEY = "capsules/t1/ab/abcd/data.zst"

_MARKERS = {
    "algo": "AES-256-GCM",
    "nonce_b64": "AAAAAAAAAAAAAAAA",
    "ciphertext_b64": "AAAA",
    "content_sha256": "0" * 64,
    "kek_ref": "kek-1",
}

# Each carries every marker field and the right algo tag, yet fails EncryptedBlob.
MALFORMED = {
    "missing-wrapped-dek": dict(_MARKERS),
    "unknown-envelope-version": {**_MARKERS, "wrapped_dek_b64": "AAAA", "envelope_version": 3},
    "wrong-field-type": {**_MARKERS, "wrapped_dek_b64": "AAAA", "nonce_b64": 7},
}


def _store_raw(inner: InMemoryWormAdapter, key: str, raw: bytes) -> None:
    inner.put_object(key, raw, compute_sha256(raw), retention_days=1)


def _inventory_digest(raw: bytes) -> str:
    # The legacy inventory pins the plain SHA-256 of the stored bytes
    # (legacy_inventory._sha256_hex), not the framed capsule digest that
    # compute_sha256 returns.
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def inner() -> InMemoryWormAdapter:
    return InMemoryWormAdapter()


@pytest.mark.parametrize("doc", MALFORMED.values(), ids=MALFORMED.keys())
def test_parse_envelope_returns_none(doc: dict[str, object]) -> None:
    assert EncryptingAdapter._parse_envelope(json.dumps(doc).encode()) is None


@pytest.mark.parametrize("doc", MALFORMED.values(), ids=MALFORMED.keys())
def test_default_read_refuses_with_the_named_error(
    inner: InMemoryWormAdapter, doc: dict[str, object]
) -> None:
    _store_raw(inner, KEY, json.dumps(doc).encode())
    wrapper = EncryptingAdapter(inner, MockKmsBackend())
    with pytest.raises(PlaintextObjectRefusedError) as info:
        wrapper.get_object(KEY)
    assert info.value.key == KEY
    assert wrapper.legacy_refusals == 1


def test_legacy_opt_in_returns_the_stored_bytes(inner: InMemoryWormAdapter) -> None:
    raw = json.dumps(MALFORMED["missing-wrapped-dek"]).encode()
    _store_raw(inner, KEY, raw)
    wrapper = EncryptingAdapter(inner, MockKmsBackend(), allow_plaintext_reads=True)
    assert wrapper.get_object(KEY) == raw
    assert wrapper.plaintext_reads == 1


def test_inventory_pin_admits_only_the_pinned_bytes(inner: InMemoryWormAdapter) -> None:
    raw = json.dumps(MALFORMED["unknown-envelope-version"]).encode()
    _store_raw(inner, KEY, raw)
    pinned = EncryptingAdapter(
        inner,
        MockKmsBackend(),
        legacy_inventory=LegacyInventory(objects={KEY: _inventory_digest(raw)}),
    )
    assert pinned.get_object(KEY) == raw

    other = EncryptingAdapter(
        inner,
        MockKmsBackend(),
        legacy_inventory=LegacyInventory(objects={KEY: "f" * 64}),
    )
    with pytest.raises(PlaintextObjectRefusedError):
        other.get_object(KEY)


def test_inventory_build_pins_a_malformed_document(inner: InMemoryWormAdapter) -> None:
    raw = json.dumps(MALFORMED["wrong-field-type"]).encode()
    _store_raw(inner, KEY, raw)
    _store_raw(inner, "capsules/t1/cd/cdef/data.zst", b"plain legacy bytes")

    inventory = build_legacy_inventory(inner)

    assert inventory.objects[KEY] == _inventory_digest(raw)
    assert "capsules/t1/cd/cdef/data.zst" in inventory


def test_a_valid_envelope_still_decrypts(inner: InMemoryWormAdapter) -> None:
    wrapper = EncryptingAdapter(inner, MockKmsBackend())
    data = b"capsule payload"
    wrapper.put_object(KEY, data, compute_sha256(data), retention_days=1)
    assert EncryptingAdapter._parse_envelope(inner.get_object(KEY)) is not None
    assert wrapper.get_object(KEY) == data
