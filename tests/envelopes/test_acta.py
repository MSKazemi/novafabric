"""Evidence Bundles as Veritas Acta signed receipts (experimental)."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.envelopes.acta import (
    RECEIPT_TYPE,
    ActaError,
    ActaUndecidableError,
    export_evidence_bundle_receipt,
    verify_receipt,
)
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair

# Published by a third party, not produced by NovaFabric: the receipt
# verifier-vectors/key-window/inside.json and its public key from
# github.com/ScopeBlind/agent-governance-testvectors (Apache-2.0).
_PUBLISHED_KEY_X = "Q6ro673tuWlBXQILASERgCJyKld3WMX6iNzZ2KIRZTM"
_PUBLISHED_RECEIPT = {
    "payload": {
        "type": "protectmcp:decision",
        "tool_name": "read_file",
        "decision": "allow",
        "issued_at": "2026-03-15T00:00:00Z",
        "issuer_id": "test:rotating:ed25519",
        "policy_digest": (
            "sha256:8ca92f7dfaaf6f4fee88f3892cd7122ab48912c0f9666f70df79b2973627b888"
        ),
    },
    "signature": {
        "alg": "EdDSA",
        "kid": "test:rotating:ed25519",
        "sig": "562df3114ab3fee70a3e794317e7e184815fd1648073082ff8a7345a7853541c"
        "bd8e2639058ab062f543aed99f750238fcb32e312d16563b3414a91a6ab26c09",
    },
}


def _published_pem() -> bytes:
    raw = base64.urlsafe_b64decode(_PUBLISHED_KEY_X + "=")
    return Ed25519PublicKey.from_public_bytes(raw).public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
    )


def _build(root: Path) -> tuple[Path, LocalSigner]:
    mp = pytest.MonkeyPatch()
    mp.setenv("NOVAFABRIC_HOME", str(root / "home"))
    mp.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "home" / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        mp.delenv(name, raising=False)
    try:
        capsule = (
            CaptureOrchestrator(base_dir=root / "runs")
            .run(command=[sys.executable, "-c", "print('hi')"])
            .capsule_dir
        )
        private, _ = generate_keypair(root / "keys")
        signer = LocalSigner(private)
        bundle = EvidenceBundleBuilder(capsule, signer, root / "bundle.zip").build()
    finally:
        mp.undo()
    return bundle, signer


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, LocalSigner]:
    return _build(tmp_path_factory.mktemp("acta"))


def test_round_trip_verifies_offline(built: tuple[Path, LocalSigner]) -> None:
    bundle, signer = built
    receipt = export_evidence_bundle_receipt(bundle, signer)
    envelope = json.loads(receipt)
    assert set(envelope) == {"payload", "signature"}
    assert envelope["signature"]["alg"] == "EdDSA"
    payload = verify_receipt(receipt, public_pem=signer.public_pem, bundle_path=bundle)
    assert payload["type"] == RECEIPT_TYPE
    assert payload["issuer_id"] == signer.keyid == envelope["signature"]["kid"]
    assert payload["issued_at"].endswith("Z")
    assert payload["subjects"]
    assert "decision" not in payload


def test_changed_payload_is_refused(built: tuple[Path, LocalSigner]) -> None:
    bundle, signer = built
    envelope = json.loads(export_evidence_bundle_receipt(bundle, signer))
    envelope["payload"]["manifest_hash"] = "sha256:" + "0" * 64
    with pytest.raises(ActaError, match="signature"):
        verify_receipt(json.dumps(envelope).encode(), public_pem=signer.public_pem)


def test_receipt_for_another_bundle_is_refused(
    built: tuple[Path, LocalSigner], tmp_path: Path
) -> None:
    bundle, signer = built
    other, _ = _build(tmp_path)
    receipt = export_evidence_bundle_receipt(bundle, signer)
    with pytest.raises(ActaError, match="differs"):
        verify_receipt(receipt, public_pem=signer.public_pem, bundle_path=other)


def test_published_third_party_receipt_verifies() -> None:
    receipt = json.dumps(_PUBLISHED_RECEIPT).encode()
    assert verify_receipt(receipt, public_pem=_published_pem())["decision"] == "allow"


def test_published_third_party_receipt_is_not_a_bundle_reference(
    built: tuple[Path, LocalSigner],
) -> None:
    receipt = json.dumps(_PUBLISHED_RECEIPT).encode()
    with pytest.raises(ActaError, match="not an Evidence Bundle"):
        verify_receipt(receipt, public_pem=_published_pem(), bundle_path=built[0])


@pytest.mark.parametrize(
    "receipt",
    [
        b"not json",
        b'{"payload": {}, "signature": "ab"}',
        b'{"payload": {}, "signature": {"alg": "ES256", "kid": "k", "sig": "ab"}}',
        b"[" * 100_000,
    ],
)
def test_unchecked_receipts_are_undecidable(receipt: bytes) -> None:
    with pytest.raises(ActaUndecidableError):
        verify_receipt(receipt, public_pem=_published_pem())


@pytest.mark.parametrize(
    "receipt",
    [
        # A repeated member name: two readers could disagree on what was signed.
        json.dumps(_PUBLISHED_RECEIPT).replace('"payload":', '"payload": {}, "payload":').encode(),
        json.dumps(
            {
                **_PUBLISHED_RECEIPT,
                "payload": {**_PUBLISHED_RECEIPT["payload"], "signature": None},
            }
        ).encode(),
    ],
)
def test_malformed_receipts_are_invalid(receipt: bytes) -> None:
    with pytest.raises(ActaError) as caught:
        verify_receipt(receipt, public_pem=_published_pem())
    assert not isinstance(caught.value, ActaUndecidableError)


def test_unverifiable_bundle_is_not_exported(tmp_path: Path) -> None:
    private, _ = generate_keypair(tmp_path / "keys")
    broken = tmp_path / "bundle.zip"
    broken.write_bytes(b"not a zip")
    with pytest.raises(ActaError, match="not a verifiable"):
        export_evidence_bundle_receipt(broken, LocalSigner(private))
