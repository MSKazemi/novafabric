"""Which stored proposal ``verify_sod`` judges when a capsule has several."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.predicates import (
    PROPOSAL_PAYLOAD_TYPE,
    PromoteTrust,
    sign_promote_envelope,
)
from novafabric.promote.verifier import governing_proposal

_TRUST = PromoteTrust(insecure_self_signed=True)


def _put(store: PromoteBundleStore, uuid: str, envelope: str, *, approved: bool) -> None:
    """Write bundles under a chosen UUID, so the UUID order is under the test's control."""
    root = store.approval_path("cap", uuid).parent.parent
    proposal = root / "proposal" / f"{uuid}.json"
    proposal.parent.mkdir(parents=True, exist_ok=True)
    proposal.write_text(json.dumps({"envelope": envelope}), encoding="utf-8")
    if approved:
        approval = store.approval_path("cap", uuid)
        approval.parent.mkdir(parents=True, exist_ok=True)
        approval.write_text(json.dumps({"envelope": "{}"}), encoding="utf-8")


def _signed(tmp_path: Path, timestamp: str) -> str:
    """A readable proposal with this timestamp, signed by a throwaway identity."""
    return _sign(tmp_path, json.dumps({"capsule_id": "cap", "timestamp": timestamp}).encode())


def _sign(tmp_path: Path, payload: bytes) -> str:
    """A proposal envelope signed by a throwaway self-signed identity."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "maker")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    key_path, cert_path = tmp_path / "maker.key", tmp_path / "maker.crt"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return sign_promote_envelope(payload, PROPOSAL_PAYLOAD_TYPE, key_path, cert_path).decode()


def test_latest_proposal_wins_whatever_the_uuid_order(tmp_path: Path) -> None:
    store = PromoteBundleStore(tmp_path)
    _put(store, "a-old", _signed(tmp_path, "2026-01-01T00:00:00+00:00"), approved=True)
    _put(store, "z-new", _signed(tmp_path, "2026-02-01T00:00:00+00:00"), approved=True)

    chosen = governing_proposal("cap", store.list_proposals("cap"), store, trust=_TRUST)

    assert chosen == "z-new"


def test_a_pending_newer_proposal_replaces_an_approved_one(tmp_path: Path) -> None:
    store = PromoteBundleStore(tmp_path)
    _put(store, "a-new", _signed(tmp_path, "2026-02-01T00:00:00+00:00"), approved=False)
    _put(store, "z-old", _signed(tmp_path, "2026-01-01T00:00:00+00:00"), approved=True)

    chosen = governing_proposal("cap", store.list_proposals("cap"), store, trust=_TRUST)

    assert chosen == "a-new"


def test_a_damaged_proposal_is_not_chosen_over_a_verifiable_one(tmp_path: Path) -> None:
    store = PromoteBundleStore(tmp_path)
    _put(store, "a-damaged", "not json", approved=True)
    _put(store, "z-good", _signed(tmp_path, "2026-01-01T00:00:00+00:00"), approved=False)

    chosen = governing_proposal("cap", store.list_proposals("cap"), store, trust=_TRUST)

    assert chosen == "z-good"


@pytest.mark.parametrize(
    "payload",
    [
        b"[" * 100_000 + b"]" * 100_000,
        b"not json",
        b"[]",
        b'{"capsule_id": "cap"}',
        b'{"capsule_id": "cap", "timestamp": "soon"}',
    ],
    ids=["nested-too-deeply", "not-json", "not-an-object", "no-timestamp", "bad-timestamp"],
)
def test_a_signed_proposal_that_cannot_be_read_is_not_passed_over(
    tmp_path: Path, payload: bytes
) -> None:
    store = PromoteBundleStore(tmp_path)
    _put(store, "a-unreadable", _sign(tmp_path, payload), approved=False)
    _put(store, "z-old", _signed(tmp_path, "2026-01-01T00:00:00+00:00"), approved=True)

    chosen = governing_proposal("cap", store.list_proposals("cap"), store, trust=_TRUST)

    assert chosen == "a-unreadable"
