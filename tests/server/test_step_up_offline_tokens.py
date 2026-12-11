"""Step-up applies to offline tokens minted with roles (owner decision A12).

ADR-0246 slice 1 exempted every credential without ``auth_time``, and offline
tokens never set it, so ``nova server issue-token --roles admin`` produced a
token that passed the step-up gate for its whole lifetime. An offline token now
carries its ``iat`` as ``auth_time``, a role-less token for a person included (it
inherits the person's roles). Only a role-less service-account token (subject
``svc:<name>``, ADR-0178) stays exempt so automation keeps working.
"""
from __future__ import annotations

import math
import time
import uuid
from pathlib import Path
from typing import Any

import jwt
import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import audit as audit_mod  # noqa: E402
from novafabric.server import rbac_store, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import numeric_date  # noqa: E402
from novafabric.server.config import ServerConfig, StepUpConfig  # noqa: E402
from novafabric.server.offline_tokens import (  # noqa: E402
    OFFLINE_TOKEN_ISSUER,
    _load_private_key,
    generate_keypair,
    issue_token,
    verify_offline_token,
)

MAX_AGE = 300


@pytest.fixture(autouse=True)
def _isolated_audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))
    monkeypatch.setattr(audit_mod, "append", lambda **kwargs: kwargs)


@pytest.fixture
def key(tmp_path: Path) -> Path:
    path = tmp_path / "keys" / "offline-key.pem"
    generate_keypair(path)
    return path


def _mint(key: Path, subject: str, roles: list[str], **claims: Any) -> str:
    """An offline token with chosen claims; ``iat=None`` drops the claim."""
    now = int(time.time())
    payload: dict[str, Any] = {
        "jti": str(uuid.uuid4()),
        "sub": subject,
        "nova_roles": roles,
        "iat": now,
        "exp": now + 86400,
        "iss": OFFLINE_TOKEN_ISSUER,
    }
    payload.update(claims)
    if payload["iat"] is None:
        del payload["iat"]
    return jwt.encode(payload, _load_private_key(key), algorithm="EdDSA")


def _client(tmp_path: Path, key: Path, *, step_up: bool = True) -> TestClient:
    cfg = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        offline_key_path=str(key),
        step_up=StepUpConfig(enabled=step_up, max_age_seconds=MAX_AGE),
    )
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _grant(client: TestClient, token: str) -> Any:
    return client.post(
        "/v0/admin/roles",
        headers={"Authorization": f"Bearer {token}"},
        json={"subject": "someone@example.com", "role": "reader"},
    )


# ── AuthContext extraction (unit) ────────────────────────────────────────────


def test_a_token_minted_with_roles_carries_its_iat_as_auth_time(
    tmp_path: Path, key: Path
) -> None:
    token = issue_token("ops@example.com", ["admin"], 1, key, db_path=tmp_path / "t.db")
    iat = jwt.decode(token, options={"verify_signature": False})["iat"]

    ctx = verify_offline_token(token, key, db_path=tmp_path / "t.db")

    assert ctx.auth_time == float(iat)
    assert ctx.inherits_subject_roles is False


def test_a_role_less_token_has_no_auth_time(tmp_path: Path, key: Path) -> None:
    token = issue_token("svc:ci", [], 1, key, db_path=tmp_path / "t.db")

    ctx = verify_offline_token(token, key, db_path=tmp_path / "t.db")

    assert ctx.auth_time is None
    assert ctx.inherits_subject_roles is True


def test_a_role_less_token_for_a_person_carries_its_iat_as_auth_time(
    tmp_path: Path, key: Path
) -> None:
    # It inherits the person's roles (an admin's, possibly), so it is gated.
    token = issue_token("ops@example.com", [], 1, key, db_path=tmp_path / "t.db")
    iat = jwt.decode(token, options={"verify_signature": False})["iat"]

    ctx = verify_offline_token(token, key, db_path=tmp_path / "t.db")

    assert ctx.auth_time == float(iat)
    assert ctx.inherits_subject_roles is True


def test_a_role_bearing_service_account_token_carries_its_iat_as_auth_time(
    tmp_path: Path, key: Path
) -> None:
    token = issue_token("svc:ci", ["admin"], 1, key, db_path=tmp_path / "t.db")
    iat = jwt.decode(token, options={"verify_signature": False})["iat"]

    ctx = verify_offline_token(token, key, db_path=tmp_path / "t.db")

    assert ctx.auth_time == float(iat)


def test_a_role_less_token_for_a_person_without_iat_is_never_fresh(
    tmp_path: Path, key: Path
) -> None:
    token = _mint(key, "ops@example.com", [], iat=None)

    ctx = verify_offline_token(token, key, db_path=tmp_path / "t.db")

    assert ctx.auth_time == 0.0


def test_a_role_bearing_token_without_iat_is_never_fresh(
    tmp_path: Path, key: Path
) -> None:
    token = _mint(key, "ops@example.com", ["admin"], iat=None)

    ctx = verify_offline_token(token, key, db_path=tmp_path / "t.db")

    assert ctx.auth_time == 0.0


def test_a_role_bearing_token_with_a_string_iat_is_never_fresh(
    tmp_path: Path, key: Path
) -> None:
    # PyJWT accepts any int()-able iat, "123" included; a NumericDate is a number.
    token = _mint(key, "ops@example.com", ["admin"], iat=str(int(time.time())))

    ctx = verify_offline_token(token, key, db_path=tmp_path / "t.db")

    assert ctx.auth_time == 0.0


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1_700_000_000, 1_700_000_000.0),
        (1_700_000_000.5, 1_700_000_000.5),
        (0, 0.0),
        (True, None),
        ("1700000000", None),
        (None, None),
        ([1], None),
        ({"t": 1}, None),
        (-1, None),
        (math.inf, None),
        (math.nan, None),
        (10**400, None),
    ],
)
def test_numeric_date_accepts_only_finite_non_negative_numbers(
    value: object, expected: float | None
) -> None:
    assert numeric_date(value) == expected


# ── The gate on a real route ─────────────────────────────────────────────────


def test_a_fresh_role_bearing_token_passes_step_up(tmp_path: Path, key: Path) -> None:
    client = _client(tmp_path, key)
    token = issue_token("ops@example.com", ["admin"], 1, key)

    resp = _grant(client, token)

    assert resp.status_code == 201, resp.text


def test_a_stale_role_bearing_token_is_refused_with_step_up_required(
    tmp_path: Path, key: Path
) -> None:
    client = _client(tmp_path, key)
    token = _mint(key, "ops@example.com", ["admin"], iat=int(time.time()) - 3600)

    resp = _grant(client, token)

    assert resp.status_code == 401, resp.text
    assert "step_up_required" in resp.text


def test_a_stale_role_bearing_token_still_reads(tmp_path: Path, key: Path) -> None:
    # Step-up gates destructive actions only; authentication itself is unchanged.
    client = _client(tmp_path, key)
    token = _mint(key, "ops@example.com", ["admin"], iat=int(time.time()) - 3600)

    resp = client.get("/v0/assets", headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 200, resp.text


def test_a_role_bearing_token_without_iat_is_refused_with_step_up_required(
    tmp_path: Path, key: Path
) -> None:
    client = _client(tmp_path, key)
    token = _mint(key, "ops@example.com", ["admin"], iat=None)

    resp = _grant(client, token)

    assert resp.status_code == 401, resp.text
    assert "step_up_required" in resp.text


def test_a_stale_role_bearing_token_passes_when_step_up_is_off(
    tmp_path: Path, key: Path
) -> None:
    client = _client(tmp_path, key, step_up=False)
    token = _mint(key, "ops@example.com", ["admin"], iat=int(time.time()) - 3600)

    resp = _grant(client, token)

    assert resp.status_code == 201, resp.text


def test_a_stale_role_less_service_account_token_stays_exempt(
    tmp_path: Path, key: Path
) -> None:
    db = tmp_path / "registry.db"
    workspace_store.create_service_account("ci", "", "test", db_path=db)
    rbac_store.assign_role("svc:ci", "admin", "test", db_path=db)
    client = _client(tmp_path, key)
    token = _mint(key, "svc:ci", [], iat=int(time.time()) - 86400)

    resp = _grant(client, token)

    assert resp.status_code == 201, resp.text


def _person_with_admin_binding(db: Path) -> None:
    """ops@example.com holds admin through a binding, not through its token.

    A service account must exist for ``require_role`` to read bindings at all
    (``workspace_store.feature_in_use``).
    """
    workspace_store.create_service_account("ci", "", "test", db_path=db)
    rbac_store.assign_role("ops@example.com", "admin", "test", db_path=db)


def test_a_fresh_role_less_token_for_a_person_passes_step_up(
    tmp_path: Path, key: Path
) -> None:
    # Control for the next test: the binding alone authorizes the grant.
    _person_with_admin_binding(tmp_path / "registry.db")
    client = _client(tmp_path, key)
    token = _mint(key, "ops@example.com", [])

    resp = _grant(client, token)

    assert resp.status_code == 201, resp.text


def test_a_stale_role_less_token_for_a_person_is_refused_with_step_up_required(
    tmp_path: Path, key: Path
) -> None:
    _person_with_admin_binding(tmp_path / "registry.db")
    client = _client(tmp_path, key)
    token = _mint(key, "ops@example.com", [], iat=int(time.time()) - 3600)

    resp = _grant(client, token)

    assert resp.status_code == 401, resp.text
    assert "step_up_required" in resp.text


def test_a_stale_role_bearing_service_account_token_is_refused_with_step_up_required(
    tmp_path: Path, key: Path
) -> None:
    workspace_store.create_service_account("ci", "", "test", db_path=tmp_path / "registry.db")
    client = _client(tmp_path, key)
    token = _mint(key, "svc:ci", ["admin"], iat=int(time.time()) - 3600)

    resp = _grant(client, token)

    assert resp.status_code == 401, resp.text
    assert "step_up_required" in resp.text
