"""Delegation chain and did:key verifiers keep their documented error contracts.

* ``verify_delegation_chain`` documents ``DelegationError`` for every failure; an
  unparseable ``not_after`` escaped as ``ValueError`` and a naive ``now`` as
  ``TypeError``.
* ``verify_credential`` documents "never raises"; a naive ``now`` raised
  ``TypeError``. ``public_key_from_did_key`` decoded an unbounded base58 string
  (quadratic time).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from novafabric.trust.delegation import (
    DelegationChain,
    DelegationError,
    Principal,
    issue_grant,
    verify_delegation_chain,
)
from novafabric.trust.did import (
    CredentialError,
    VerifiableCredential,
    did_key_from_public_key,
    issue_credential,
    public_key_from_did_key,
    verify_credential,
)


def _principal(name: str) -> tuple[Principal, Ed25519PrivateKey]:
    key = Ed25519PrivateKey.generate()
    return Principal(id=name, public_key=key.public_key().public_bytes_raw()), key


def _future(hours: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


# --------------------------------------------------------------------------- delegation


def test_unparseable_not_after_in_a_chain_is_a_delegation_error() -> None:
    user, user_k = _principal("user:alice")
    agent, _ = _principal("agent:planner")
    grant = issue_grant(user_k, granter=user, grantee=agent, scope={"read"},
                        not_after=_future(1))
    # The signature covers not_after, so a forged value fails authenticity first;
    # build the bad grant as its granter would (re-signed) to reach the parser.
    bad = grant.model_copy(update={"not_after": "next tuesday"})
    from novafabric.trust import delegation as mod

    payload = mod._signing_payload(
        granter_id=bad.granter_id, granter_public_key=bad.granter_public_key,
        grantee_id=bad.grantee_id, grantee_public_key=bad.grantee_public_key,
        scope=list(bad.scope), not_after=bad.not_after, grant_ref=bad.grant_ref,
    )
    bad = bad.model_copy(update={"signature": user_k.sign(payload)})
    with pytest.raises(DelegationError, match="not an ISO-8601 time"):
        verify_delegation_chain(DelegationChain(grants=[bad]), trusted_roots=[user])


def test_issue_grant_refuses_an_unparseable_not_after() -> None:
    user, user_k = _principal("user:alice")
    agent, _ = _principal("agent:planner")
    with pytest.raises(DelegationError, match="not an ISO-8601 time"):
        issue_grant(user_k, granter=user, grantee=agent, scope={"read"}, not_after="soon")


def test_naive_now_is_read_as_utc_not_a_type_error() -> None:
    user, user_k = _principal("user:alice")
    agent, _ = _principal("agent:planner")
    grant = issue_grant(user_k, granter=user, grantee=agent, scope={"read"},
                        not_after="2030-01-01T00:00:00+00:00")
    chain = DelegationChain(grants=[grant])
    before = datetime(2029, 12, 31, 23, 0, 0)  # naive, an hour before expiry in UTC
    after = datetime(2030, 1, 1, 0, 0, 1)  # naive, one second after
    assert verify_delegation_chain(chain, trusted_roots=[user], now=before).effective_scope == {
        "read"
    }
    with pytest.raises(DelegationError, match="expired"):
        verify_delegation_chain(chain, trusted_roots=[user], now=after)


def test_naive_not_after_and_aware_now_still_compare() -> None:
    user, user_k = _principal("user:alice")
    agent, _ = _principal("agent:planner")
    grant = issue_grant(user_k, granter=user, grantee=agent, scope={"read"},
                        not_after="2030-01-01T00:00:00")
    now = datetime(2029, 6, 1, tzinfo=timezone.utc)
    result = verify_delegation_chain(DelegationChain(grants=[grant]), trusted_roots=[user],
                                     now=now)
    assert result.effective_principal.id == "agent:planner"


# --------------------------------------------------------------------------- did:key / VC


def _vc(expires_at: str) -> VerifiableCredential:
    key = Ed25519PrivateKey.generate()
    did = did_key_from_public_key(key.public_key().public_bytes_raw())
    return issue_credential(key, issuer_did=did, subject_did=did, authorization=["x"],
                            expires_at=expires_at)


def test_verify_credential_with_naive_now_never_raises() -> None:
    vc = _vc("2030-01-01T00:00:00+00:00")
    assert verify_credential(vc, now=datetime(2029, 1, 1)).valid is True
    expired = verify_credential(vc, now=datetime(2031, 1, 1))
    assert expired.valid is False
    assert expired.reason == "credential is expired"


def test_verify_credential_with_aware_now_unchanged() -> None:
    vc = _vc(_future(1))
    assert verify_credential(vc, now=datetime.now(timezone.utc)).valid is True


def test_oversized_did_key_is_refused_before_decoding() -> None:
    huge = "did:key:z" + "1" * 1_000_000
    with pytest.raises(CredentialError, match="base58 characters"):
        public_key_from_did_key(huge)


def test_did_key_at_the_bound_is_decoded_and_rejected_on_content() -> None:
    # 128 characters: decoded, then rejected for the wrong multicodec/length.
    with pytest.raises(CredentialError) as info:
        public_key_from_did_key("did:key:z" + "2" * 128)
    assert "base58 characters" not in str(info.value)


def test_real_did_key_still_resolves() -> None:
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes_raw()
    did = did_key_from_public_key(pub)
    assert len(did) - len("did:key:z") == 47
    assert public_key_from_did_key(did) == pub


def test_oversized_issuer_did_makes_the_credential_invalid_not_slow() -> None:
    vc = _vc(_future(1)).model_copy(update={"issuer_did": "did:key:z" + "1" * 100_000})
    result = verify_credential(vc)
    assert result.valid is False
    assert result.reason is not None and "unresolvable" in result.reason
