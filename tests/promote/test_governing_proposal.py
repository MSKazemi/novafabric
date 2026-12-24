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
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    APPROVAL_PAYLOAD_TYPE,
    PROPOSAL_PAYLOAD_TYPE,
    PromoteTrust,
    build_approval_predicate,
    build_policy_predicate,
    build_proposal_predicate,
    sign_promote_envelope,
)
from novafabric.promote.verifier import VerifyResult, governing_proposal, verify_sod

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


class _Signers:
    """A bundle store and a policy, with the two fixture identities that sign for them."""

    def __init__(self, root: Path, proposer: tuple[Path, Path], approver: tuple[Path, Path]):
        self.store = PromoteBundleStore(root)
        self._policies = PolicyStore(root / "merkle.db")
        policy = json.dumps(build_policy_predicate(["proposer"], ["approver"]))
        self._version = str(self._policies.put(policy))
        self._proposer, self._approver = proposer, approver

    def put(
        self,
        uuid: str,
        proposed_at: object,
        *,
        decision: str | None = "approved",
        approved_at: object = "2026-03-01T00:00:00+00:00",
    ) -> None:
        """Store a proposal, and its approval unless *decision* is None."""
        proposal = build_proposal_predicate(
            "cap", "a" * 64, "staging", "a justification that is long enough", "proposer",
            self._version,
        )
        self.put_payload(uuid, json.dumps(proposal | {"timestamp": proposed_at}).encode())
        if decision is None:
            return
        approval = build_approval_predicate(
            self.store.get_proposal("cap", uuid), decision, "approver"
        )
        envelope = sign_promote_envelope(
            json.dumps(approval | {"timestamp": approved_at}).encode(),
            APPROVAL_PAYLOAD_TYPE,
            *self._approver,
        )
        self.store.put_approval("cap", envelope, uuid)

    def put_payload(self, uuid: str, payload: bytes) -> None:
        envelope = sign_promote_envelope(payload, PROPOSAL_PAYLOAD_TYPE, *self._proposer)
        _put(self.store, uuid, envelope.decode(), approved=False)

    def verify(self) -> VerifyResult:
        return verify_sod("cap", self._policies, self.store, trust=_TRUST)


@pytest.fixture
def signers(
    tmp_path: Path,
    proposer_key_path: Path,
    proposer_cert_path: Path,
    approver_key_path: Path,
    approver_cert_path: Path,
) -> _Signers:
    return _Signers(
        tmp_path,
        (proposer_key_path, proposer_cert_path),
        (approver_key_path, approver_cert_path),
    )


def test_the_refusal_names_the_proposal_that_is_not_an_object(signers: _Signers) -> None:
    signers.put_payload("m-unreadable", b"[]")
    signers.put("z-newer", "2026-02-01T00:00:00+00:00")

    result = signers.verify()

    assert (result.passed, result.exit_code) == (False, 3)
    assert "the signed proposal is not a JSON object" in result.message
    assert "'m-unreadable'" in result.message


@pytest.mark.parametrize(
    ("proposed_at", "approved_at", "names"),
    [
        ("soon", "2026-03-01T00:00:00+00:00", "in proposal 'm-unreadable'"),
        ("2026-02-01T00:00:00+00:00", "soon", "in the approval of proposal 'm-unreadable'"),
        (None, None, "in proposal 'm-unreadable'"),
    ],
    ids=["proposal", "approval", "both"],
)
def test_the_refusal_names_the_record_without_a_readable_time(
    signers: _Signers, proposed_at: object, approved_at: object, names: str
) -> None:
    signers.put("m-unreadable", proposed_at, approved_at=approved_at)
    signers.put("z-older", "2026-01-01T00:00:00+00:00")

    result = signers.verify()

    assert (result.passed, result.exit_code) == (False, 7)
    assert result.message == f"timestamp missing or unparseable {names}"


@pytest.mark.parametrize("decision", [None, "rejected"])
@pytest.mark.parametrize(("approved", "other"), [("a", "z"), ("z", "a")])
def test_of_two_proposals_with_the_same_time_the_unapproved_one_decides(
    signers: _Signers, approved: str, other: str, decision: str | None
) -> None:
    signers.put(approved, "2026-02-01T00:00:00+00:00")
    assert signers.verify().passed

    signers.put(other, "2026-02-01T01:00:00+01:00", decision=decision)  # the same moment

    result = signers.verify()
    assert (result.passed, result.exit_code) == (False, 8), result.message


def test_two_approved_proposals_with_the_same_time_still_pass(signers: _Signers) -> None:
    signers.put("a", "2026-02-01T00:00:00+00:00")
    signers.put("z", "2026-02-01T00:00:00+00:00")

    assert signers.verify().passed
