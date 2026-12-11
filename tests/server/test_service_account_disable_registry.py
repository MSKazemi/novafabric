"""Disabling a service account records its token in the revocation registry (A13).

``POST /v0/service-accounts/{id}/disable`` revoked the account's token only in
``<key-stem>-tokens.db`` beside the key and relied on the disabled flag. It now
also records the token's ``jti`` in the server registry
(``offline_token_revocations``), which every offline-token request checks.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("jwt")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import offline_revocations, rbac_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

TEST_TOKEN = "test-local-token-sa-registry"
ADMIN = {"Authorization": f"Bearer {TEST_TOKEN}"}


def _db(tmp_path: Path) -> Path:
    return tmp_path / "test.db"


def _key(tmp_path: Path) -> Path:
    return tmp_path / "keys" / "offline-key.pem"


def _client(tmp_path: Path) -> TestClient:
    cfg = ServerConfig(
        db_path=str(_db(tmp_path)),
        local_token=TEST_TOKEN,
        offline_key_path=str(_key(tmp_path)),
    )
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _create(client: TestClient, tmp_path: Path, name: str = "ci-ingest") -> dict[str, Any]:
    resp = client.post("/v0/service-accounts", json={"name": name}, headers=ADMIN)
    assert resp.status_code == 201, resp.text
    body: dict[str, Any] = resp.json()
    rbac_store.assign_role(f"svc:{name}", "reader", "test", db_path=_db(tmp_path))
    return body


def _status(client: TestClient, token: str) -> int:
    return client.get("/v0/assets", headers={"Authorization": f"Bearer {token}"}).status_code


def _disable(client: TestClient, account_id: str) -> Any:
    return client.post(f"/v0/service-accounts/{account_id}/disable", headers=ADMIN)


def _registry_row(tmp_path: Path, token_id: str) -> tuple[Any, ...] | None:
    conn = sqlite3.connect(str(_db(tmp_path)))
    try:
        row = conn.execute(
            "SELECT token_id, reason FROM offline_token_revocations WHERE token_id = ?",
            (token_id,),
        ).fetchone()
    finally:
        conn.close()
    return tuple(row) if row is not None else None


def _set_flag(tmp_path: Path, account_id: str, *, disabled: int) -> None:
    conn = sqlite3.connect(str(_db(tmp_path)))
    try:
        conn.execute(
            "UPDATE service_accounts SET disabled = ? WHERE id = ?", (disabled, account_id)
        )
        conn.commit()
    finally:
        conn.close()


def test_disable_records_the_token_in_the_registry(tmp_path: Path) -> None:
    client = _client(tmp_path)
    body = _create(client, tmp_path)
    assert _status(client, body["token"]) == 200

    resp = _disable(client, body["service_account"]["id"])

    assert resp.status_code == 200, resp.text
    assert resp.json()["token_revoked"] is True
    assert _registry_row(tmp_path, body["token_id"]) == (
        body["token_id"],
        "service account disabled",
    )
    assert offline_revocations.is_revoked(body["token_id"], db_path=_db(tmp_path))
    assert _status(client, body["token"]) == 401


def test_the_registry_record_outlives_the_disabled_flag(tmp_path: Path) -> None:
    """If the flag is ever cleared (manual SQL, a future re-enable), the token stays dead."""
    client = _client(tmp_path)
    body = _create(client, tmp_path)
    account_id = body["service_account"]["id"]
    # Remove the file-based record so only the registry can refuse the token.
    (tmp_path / "keys" / "offline-key-tokens.db").unlink()

    assert _disable(client, account_id).status_code == 200
    _set_flag(tmp_path, account_id, disabled=0)

    assert _status(client, body["token"]) == 401


def test_without_the_file_record_the_registry_still_revokes(tmp_path: Path) -> None:
    """The file path raises KeyError when its DB lost the row; token_revoked was False."""
    client = _client(tmp_path)
    body = _create(client, tmp_path)
    (tmp_path / "keys" / "offline-key-tokens.db").unlink()

    resp = _disable(client, body["service_account"]["id"])

    assert resp.status_code == 200, resp.text
    assert resp.json()["token_revoked"] is True
    assert _registry_row(tmp_path, body["token_id"]) is not None


def test_a_registry_failure_still_disables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path)
    body = _create(client, tmp_path)

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(offline_revocations, "revoke", _boom)
    resp = _disable(client, body["service_account"]["id"])

    assert resp.status_code == 200, resp.text
    # The file-based revocation still ran, and the flag refuses the token.
    assert resp.json()["token_revoked"] is True
    assert resp.json()["disabled"] is True
    assert _status(client, body["token"]) == 401
    assert _registry_row_absent(tmp_path, body["token_id"])


def test_a_registry_and_file_failure_reports_token_not_revoked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path)
    body = _create(client, tmp_path)
    (tmp_path / "keys" / "offline-key-tokens.db").unlink()

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise OSError("read-only file system")

    monkeypatch.setattr(offline_revocations, "revoke", _boom)
    resp = _disable(client, body["service_account"]["id"])

    assert resp.status_code == 200, resp.text
    assert resp.json()["token_revoked"] is False
    # The disabled flag alone still refuses the token.
    assert _status(client, body["token"]) == 401


def test_an_account_without_a_token_id_writes_no_registry_row(tmp_path: Path) -> None:
    client = _client(tmp_path)
    body = _create(client, tmp_path)
    account_id = body["service_account"]["id"]
    conn = sqlite3.connect(str(_db(tmp_path)))
    try:
        conn.execute("UPDATE service_accounts SET token_jti = NULL WHERE id = ?", (account_id,))
        conn.commit()
    finally:
        conn.close()

    resp = _disable(client, account_id)

    assert resp.status_code == 200, resp.text
    assert resp.json()["token_revoked"] is False
    assert not offline_revocations.is_revoked(body["token_id"], db_path=_db(tmp_path))


def _registry_row_absent(tmp_path: Path, token_id: str) -> bool:
    return not offline_revocations.is_revoked(token_id, db_path=_db(tmp_path))
