"""IdP delegation token import: pinned anchors, fail closed (experimental).

The token is built from fixed Ed25519 seed bytes and fixed timestamps, so its
bytes are the same on every run. No network, no wall clock.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa, utils

from novafabric.trust.delegation import (
    DelegationChain,
    DelegationError,
    Principal,
    issue_grant,
)
from novafabric.trust.delegation_import import (
    DelegationTokenError,
    TrustedIssuer,
    import_delegation_token,
    verify_token_delegation,
)

AT = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
ISS = "https://idp.example.test"
AUD = "https://tools.example.test"
IDP_KEY = ed25519.Ed25519PrivateKey.from_private_bytes(b"\x01" * 32)
AGENT_KEY = ed25519.Ed25519PrivateKey.from_private_bytes(b"\x02" * 32)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _pem(key: Any) -> str:
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")


def _claims(**changes: Any) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "iss": ISS,
        "aud": AUD,
        "sub": "user:alice",
        "act": {"sub": "agent:planner", "act": {"sub": "agent:gateway"}},
        "scope": "read write",
        "iat": int((AT - timedelta(hours=1)).timestamp()),
        "exp": int((AT + timedelta(hours=1)).timestamp()),
        "jti": "t-1",
    }
    claims.update(changes)
    return {k: v for k, v in claims.items() if v is not None}


def _token(claims: dict[str, Any], header: dict[str, Any] | None = None) -> str:
    head = header or {"alg": "EdDSA", "kid": "k1", "typ": "JWT"}
    signed = f"{_b64(json.dumps(head).encode())}.{_b64(json.dumps(claims).encode())}"
    return f"{signed}.{_b64(IDP_KEY.sign(signed.encode('ascii')))}"


def _anchors(pem: str | None = None) -> list[TrustedIssuer]:
    return [TrustedIssuer(issuer=ISS, audience=AUD, keys={"k1": pem or _pem(IDP_KEY)})]


def _principal(name: str, key: ed25519.Ed25519PrivateKey) -> Principal:
    return Principal(id=name, public_key=key.public_key().public_bytes_raw())


def _chain(scope: set[str], hours: float = 0.5) -> tuple[DelegationChain, Principal]:
    agent = _principal("agent:planner", AGENT_KEY)
    worker = _principal("agent:worker", ed25519.Ed25519PrivateKey.from_private_bytes(b"\x03" * 32))
    grant = issue_grant(
        AGENT_KEY,
        granter=agent,
        grantee=worker,
        scope=scope,
        not_after=(AT + timedelta(hours=hours)).isoformat(),
    )
    return DelegationChain(grants=[grant]), agent


def test_import_records_claims_and_never_the_token() -> None:
    token = _token(_claims())
    got = import_delegation_token(token, trusted_issuers=_anchors(), at=AT)
    assert (got.subject, got.actor, got.prior_actors) == (
        "user:alice",
        "agent:planner",
        ("agent:gateway",),
    )
    assert got.scope == ("read", "write")
    assert (got.revocation, got.run_binding) == ("not_checked", "not_proven")
    dumped = got.model_dump_json()
    assert all(part not in dumped for part in token.split("."))


def test_chain_signed_by_the_actor_verifies() -> None:
    chain, agent = _chain({"read"})
    result = verify_token_delegation(
        _token(_claims()), trusted_issuers=_anchors(), chain=chain, actor_keys=[agent], at=AT
    )
    assert result.chain_verified
    assert result.effective_principal_id == "agent:worker"
    assert result.effective_scope == frozenset({"read"})


def test_token_alone_is_not_reported_as_a_verified_chain() -> None:
    result = verify_token_delegation(_token(_claims()), trusted_issuers=_anchors(), at=AT)
    assert not result.chain_verified
    assert result.effective_principal_id == "agent:planner"


@pytest.mark.parametrize(
    ("scope", "hours"), [({"read", "deploy"}, 0.5), ({"read"}, 2.0)]
)
def test_chain_may_not_exceed_the_token(scope: set[str], hours: float) -> None:
    chain, agent = _chain(scope, hours)
    with pytest.raises(DelegationTokenError):
        verify_token_delegation(
            _token(_claims()), trusted_issuers=_anchors(), chain=chain, actor_keys=[agent], at=AT
        )


def test_chain_without_a_pinned_actor_key_is_refused() -> None:
    chain, _ = _chain({"read"})
    with pytest.raises(DelegationTokenError):
        verify_token_delegation(
            _token(_claims()), trusted_issuers=_anchors(), chain=chain, at=AT
        )


def test_chain_signed_with_another_key_is_refused() -> None:
    chain, _ = _chain({"read"})
    other = _principal("agent:planner", IDP_KEY)
    with pytest.raises(DelegationError):
        verify_token_delegation(
            _token(_claims()), trusted_issuers=_anchors(), chain=chain, actor_keys=[other], at=AT
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": "https://other.example.test"},
        {"aud": "https://other.example.test"},
        {"aud": None},
        {"sub": None},
        {"sub": "\ud800"},
        {"act": None},
        {"act": "agent:planner"},
        {"act": {}},
        {"act": {"sub": "agent:planner", "iss": "https://other.example.test"}},
        {"scope": None},
        {"scope": ""},
        {"scp": ["deploy"]},
        {"exp": None},
        {"exp": True},
        {"exp": 1e30},
        {"exp": int(AT.timestamp())},
        {"nbf": int((AT + timedelta(seconds=1)).timestamp())},
        {"iat": int((AT + timedelta(seconds=1)).timestamp())},
    ],
)
def test_bad_claims_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(DelegationTokenError):
        import_delegation_token(_token(_claims(**changes)), trusted_issuers=_anchors(), at=AT)


def test_deeply_nested_act_is_refused() -> None:
    act: dict[str, Any] = {"sub": "a"}
    for _ in range(9):
        act = {"sub": "a", "act": act}
    with pytest.raises(DelegationTokenError):
        import_delegation_token(_token(_claims(act=act)), trusted_issuers=_anchors(), at=AT)


@pytest.mark.parametrize(
    "header",
    [
        {"alg": "none", "kid": "k1"},
        {"alg": "HS256", "kid": "k1"},
        {"alg": "RS256", "kid": "k1"},
        {"alg": "EdDSA"},
        {"alg": "EdDSA", "kid": "unknown"},
        {"alg": "EdDSA", "kid": "k1", "crit": ["x"]},
    ],
)
def test_bad_headers_are_refused(header: dict[str, Any]) -> None:
    with pytest.raises(DelegationTokenError):
        import_delegation_token(_token(_claims(), header), trusted_issuers=_anchors(), at=AT)


def test_tampered_payload_is_refused() -> None:
    head, _, signature = _token(_claims()).split(".")
    forged = _b64(json.dumps(_claims(scope="deploy")).encode())
    with pytest.raises(DelegationTokenError, match="signature"):
        import_delegation_token(
            f"{head}.{forged}.{signature}", trusted_issuers=_anchors(), at=AT
        )


@pytest.mark.parametrize("token", ["", "a.b", "a.b.c.d", "!!.??.--", "é.b.c", "a" * 20000])
def test_malformed_tokens_are_refused(token: str) -> None:
    with pytest.raises(DelegationTokenError):
        import_delegation_token(token, trusted_issuers=_anchors(), at=AT)


def test_naive_check_time_is_refused() -> None:
    with pytest.raises(DelegationTokenError):
        import_delegation_token(
            _token(_claims()), trusted_issuers=_anchors(), at=AT.replace(tzinfo=None)
        )


def test_es256_and_rs256_verify() -> None:
    body = _b64(json.dumps(_claims()).encode())

    ec_key = ec.generate_private_key(ec.SECP256R1())
    signed = f"{_b64(json.dumps({'alg': 'ES256', 'kid': 'k1'}).encode())}.{body}"
    r, s = utils.decode_dss_signature(ec_key.sign(signed.encode(), ec.ECDSA(hashes.SHA256())))
    token = f"{signed}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    got = import_delegation_token(token, trusted_issuers=_anchors(_pem(ec_key)), at=AT)
    assert got.algorithm == "ES256"

    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signed = f"{_b64(json.dumps({'alg': 'RS256', 'kid': 'k1'}).encode())}.{body}"
    sig = rsa_key.sign(signed.encode(), padding.PKCS1v15(), hashes.SHA256())
    got = import_delegation_token(
        f"{signed}.{_b64(sig)}", trusted_issuers=_anchors(_pem(rsa_key)), at=AT
    )
    assert got.algorithm == "RS256"
