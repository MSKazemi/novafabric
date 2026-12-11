"""OIDC tokens must name a subject and an issue time (owner decision A15).

``verify_token`` required only ``exp``/``iss``/``aud``: a token with no ``sub``
(or ``""``) authenticated as the empty subject, a token with no ``iat`` was
accepted, and ``float(payload["auth_time"])`` on a non-numeric ``auth_time``
raised out of the dependency as a 500. Now ``sub`` must be a non-empty string,
``iat`` a NumericDate, and ``auth_time`` (optional) a NumericDate no later than
``iat``; every violation is a 401.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

jwt = pytest.importorskip("jwt")
pytest.importorskip("fastapi")

from cryptography.hazmat.primitives.asymmetric.rsa import (  # noqa: E402
    RSAPrivateKey,
    generate_private_key,
)
from fastapi.testclient import TestClient  # noqa: E402
from jwt.algorithms import RSAAlgorithm  # noqa: E402

import novafabric.server.auth as auth_mod  # noqa: E402
from novafabric.serve import audit as audit_mod  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import (  # noqa: E402
    AUTH_TIME_LEEWAY_SECONDS,
    JwksCache,
    _oidc_identity_claims,
    _Unauthenticated,
)
from novafabric.server.config import OidcConfig, ServerConfig, StepUpConfig  # noqa: E402

ISSUER = "https://oidc.example.com"
AUDIENCE = "nova-server"
KID = "a15-kid"
_ABSENT = object()


@pytest.fixture(scope="module")
def rsa_key() -> RSAPrivateKey:
    return generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def _isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rsa_key: RSAPrivateKey
) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))
    monkeypatch.setattr(audit_mod, "append", lambda **kwargs: kwargs)
    jwk = json.loads(RSAAlgorithm.to_jwk(rsa_key.public_key())) | {"kid": KID, "alg": "RS256"}
    monkeypatch.setattr(JwksCache, "get_key", lambda self, kid: jwk if kid == KID else None)
    monkeypatch.setattr(auth_mod, "_jwks_cache", None)


def _token(key: RSAPrivateKey, roles: list[str] | None = None, **claims: Any) -> str:
    """An IdP token; pass ``claim=_ABSENT`` to leave a claim out."""
    now = int(time.time())
    payload: dict[str, Any] = {
        "sub": "user@example.com",
        "aud": AUDIENCE,
        "iss": ISSUER,
        "iat": now,
        "exp": now + 3600,
        "nova_roles": roles or ["reader"],
    }
    payload.update(claims)
    payload = {k: v for k, v in payload.items() if v is not _ABSENT}
    return jwt.encode(payload, key, algorithm="RS256", headers={"kid": KID})


def _client(tmp_path: Path, *, step_up: bool = False) -> TestClient:
    cfg = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        oidc=OidcConfig(issuer_url=ISSUER, audience=AUDIENCE),
        step_up=StepUpConfig(enabled=step_up, max_age_seconds=300),
    )
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _get(client: TestClient, token: str) -> Any:
    return client.get("/v0/assets", headers={"Authorization": f"Bearer {token}"})


# ── Through the server ───────────────────────────────────────────────────────


def test_a_token_with_sub_and_iat_authenticates(
    tmp_path: Path, rsa_key: RSAPrivateKey
) -> None:
    resp = _get(_client(tmp_path), _token(rsa_key))

    assert resp.status_code == 200, resp.text


def test_a_numeric_auth_time_before_iat_authenticates(
    tmp_path: Path, rsa_key: RSAPrivateKey
) -> None:
    now = int(time.time())
    resp = _get(_client(tmp_path), _token(rsa_key, iat=now, auth_time=now - 120))

    assert resp.status_code == 200, resp.text


def test_an_auth_time_within_the_leeway_after_iat_authenticates(
    tmp_path: Path, rsa_key: RSAPrivateKey
) -> None:
    now = int(time.time())
    resp = _get(_client(tmp_path), _token(rsa_key, iat=now - 30, auth_time=now))

    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize(
    "claims",
    [
        pytest.param({"sub": _ABSENT}, id="sub-missing"),
        pytest.param({"sub": ""}, id="sub-empty"),
        pytest.param({"sub": "   "}, id="sub-blank"),
        pytest.param({"iat": _ABSENT}, id="iat-missing"),
        pytest.param({"iat": str(int(time.time()))}, id="iat-string"),
        pytest.param({"auth_time": "yesterday"}, id="auth_time-word"),
        pytest.param({"auth_time": str(int(time.time()))}, id="auth_time-numeric-string"),
        pytest.param({"auth_time": {"t": 1}}, id="auth_time-object"),
        pytest.param({"auth_time": [1]}, id="auth_time-array"),
        pytest.param({"auth_time": True}, id="auth_time-bool"),
        pytest.param({"auth_time": -5}, id="auth_time-negative"),
        pytest.param({"auth_time": 10**400}, id="auth_time-overflow"),
        pytest.param({"auth_time": int(time.time()) + 86400}, id="auth_time-after-iat"),
    ],
)
def test_a_token_with_a_missing_or_malformed_identity_claim_gets_401(
    tmp_path: Path, rsa_key: RSAPrivateKey, claims: dict[str, Any]
) -> None:
    resp = _get(_client(tmp_path), _token(rsa_key, **claims))

    assert resp.status_code == 401, resp.text
    assert "unauthenticated" in resp.text


# ── Freshness feeds step-up ──────────────────────────────────────────────────


def _grant(client: TestClient, token: str) -> Any:
    return client.post(
        "/v0/admin/roles",
        headers={"Authorization": f"Bearer {token}"},
        json={"subject": "someone@example.com", "role": "reader"},
    )


def test_step_up_reads_auth_time_over_a_fresh_iat(
    tmp_path: Path, rsa_key: RSAPrivateKey
) -> None:
    # A refreshed token: newly issued, but the login behind it is an hour old.
    now = int(time.time())
    token = _token(rsa_key, ["admin"], iat=now, auth_time=now - 3600)

    resp = _grant(_client(tmp_path, step_up=True), token)

    assert resp.status_code == 401, resp.text
    assert "step_up_required" in resp.text


def test_an_auth_time_of_zero_is_stale_not_absent(
    tmp_path: Path, rsa_key: RSAPrivateKey
) -> None:
    # `auth_time or iat` used to read 0 as absent and fall back to a fresh iat.
    token = _token(rsa_key, ["admin"], auth_time=0)

    resp = _grant(_client(tmp_path, step_up=True), token)

    assert resp.status_code == 401, resp.text
    assert "step_up_required" in resp.text


def test_step_up_falls_back_to_iat_without_auth_time(
    tmp_path: Path, rsa_key: RSAPrivateKey
) -> None:
    resp = _grant(_client(tmp_path, step_up=True), _token(rsa_key, ["admin"]))

    assert resp.status_code == 201, resp.text


# ── The claim check (unit) ───────────────────────────────────────────────────


def test_identity_claims_prefer_auth_time() -> None:
    assert _oidc_identity_claims({"sub": "u", "iat": 2000, "auth_time": 1000}) == (
        "u",
        1000.0,
    )


def test_identity_claims_fall_back_to_iat() -> None:
    assert _oidc_identity_claims({"sub": "u", "iat": 2000}) == ("u", 2000.0)
    assert _oidc_identity_claims({"sub": "u", "iat": 2000, "auth_time": None}) == (
        "u",
        2000.0,
    )


def test_identity_claims_allow_auth_time_up_to_the_leeway() -> None:
    edge = 2000 + AUTH_TIME_LEEWAY_SECONDS
    assert _oidc_identity_claims({"sub": "u", "iat": 2000, "auth_time": edge}) == (
        "u",
        edge,
    )
    with pytest.raises(_Unauthenticated, match="later than 'iat'"):
        _oidc_identity_claims({"sub": "u", "iat": 2000, "auth_time": edge + 1})


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"iat": 1}, "'sub'"),
        ({"sub": None, "iat": 1}, "'sub'"),
        ({"sub": 7, "iat": 1}, "'sub'"),
        ({"sub": "", "iat": 1}, "'sub'"),
        ({"sub": "u"}, "'iat'"),
        ({"sub": "u", "iat": "1"}, "'iat'"),
        ({"sub": "u", "iat": float("nan")}, "'iat'"),
        ({"sub": "u", "iat": 1, "auth_time": "1"}, "'auth_time'"),
        ({"sub": "u", "iat": 1, "auth_time": float("inf")}, "'auth_time'"),
    ],
)
def test_identity_claims_refuse_malformed_values(
    payload: dict[str, Any], message: str
) -> None:
    with pytest.raises(_Unauthenticated, match=message):
        _oidc_identity_claims(payload)
