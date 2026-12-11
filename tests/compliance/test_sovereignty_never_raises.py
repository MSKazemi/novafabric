"""verify_site_seal "never raises": a registered key that is not bytes is a False.

A key loaded from a config file as a hex or base64 string made
``Ed25519PublicKey.from_public_bytes`` raise TypeError, which escaped the
verifier although its docstring promises a failure is ``False``.
"""

from __future__ import annotations

import base64
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from novafabric.compliance.sovereignty import issue_site_seal, verify_site_seal

_DIGEST = "sha256:" + "a" * 64


def _seal_and_raw() -> tuple[Any, bytes]:
    key = Ed25519PrivateKey.generate()
    seal = issue_site_seal(key, jurisdiction="EU", content_digest=_DIGEST)
    return seal, key.public_key().public_bytes_raw()


@pytest.mark.parametrize(
    "encode",
    [
        lambda raw: raw.hex(),  # hex string
        lambda raw: base64.b64encode(raw).decode(),  # base64 string
        lambda raw: 12345,  # not a buffer at all
        lambda raw: [raw],  # wrong container
    ],
    ids=["hex", "base64", "int", "list"],
)
def test_non_bytes_registered_key_is_false_not_an_exception(encode) -> None:
    seal, raw = _seal_and_raw()
    assert verify_site_seal(seal, jurisdiction_pubkeys={"EU": encode(raw)}) is False


def test_bytes_like_registered_key_still_verifies() -> None:
    seal, raw = _seal_and_raw()
    assert verify_site_seal(seal, jurisdiction_pubkeys={"EU": raw}) is True
    assert verify_site_seal(seal, jurisdiction_pubkeys={"EU": bytearray(raw)}) is True
    assert verify_site_seal(seal, jurisdiction_pubkeys={"EU": memoryview(raw)}) is True


def test_a_bytes_like_key_for_another_signer_is_false() -> None:
    seal, _ = _seal_and_raw()
    other = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    assert verify_site_seal(seal, jurisdiction_pubkeys={"EU": bytearray(other)}) is False


def test_wrong_length_bytes_key_is_false() -> None:
    seal, raw = _seal_and_raw()
    assert verify_site_seal(seal, jurisdiction_pubkeys={"EU": raw[:16]}) is False
