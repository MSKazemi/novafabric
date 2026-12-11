"""Serve read endpoint for the dashboard admin console (ADR-0193 slice 2).

``GET /api/admin/api-keys`` returns a read-only, secret-free projection of the
API-key store for the Layer A/B dashboard. The dashboard never creates or
revokes keys from serve — those flows live behind the RBAC-gated
``/v0/api-keys`` server resource.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app
from novafabric.server.api_keys import create_key, parse_key, revoke_key

TOKEN = "testtoken"
H = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**H, "Authorization": f"Bearer {TOKEN}"}

_SHAPE_KEYS = {
    "key_id",
    "owner",
    "roles",
    "workspace",
    "created_at",
    "expires_at",
    "last_used_at",
    "revoked_at",
    "status",
}


@pytest.fixture(autouse=True)
def _tmp_audit_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "audit.jsonl"

    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(path))
    return path


def _client(tmp_path: Path, db: Path | None) -> TestClient:
    base = tmp_path / "capsules"
    base.mkdir(exist_ok=True)
    app = create_app(token=TOKEN, capsule_dir=base, db_path=db, static_dir=None)
    return TestClient(app)


def test_requires_token(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    create_key("alice@x", ["reader"], actor="seed", db_path=db)
    client = _client(tmp_path, db)
    r = client.get("/api/admin/api-keys", headers=H)
    assert r.status_code == 401


def test_shape_and_no_secrets(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    key, _ = create_key(
        "alice@x", ["reader", "writer"], actor="seed", db_path=db, workspace="ml"
    )
    _, secret = parse_key(key)  # type: ignore[misc]
    client = _client(tmp_path, db)

    r = client.get("/api/admin/api-keys", headers=AUTH_HEADERS)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"keys", "total", "truncated"}
    assert body["total"] == 1
    assert body["truncated"] is False
    row = body["keys"][0]
    assert set(row) == _SHAPE_KEYS
    assert row["owner"] == "alice@x"
    assert row["roles"] == ["reader", "writer"]
    assert row["workspace"] == "ml"
    assert row["status"] == "active"
    # never secrets or hashes
    dumped = r.text
    assert secret not in dumped
    assert "secret_sha256" not in dumped
    assert hashlib.sha256(secret.encode()).hexdigest() not in dumped


def test_status_revoked(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    _, record = create_key("alice@x", ["reader"], actor="seed", db_path=db)
    revoke_key(record["key_id"], actor="seed", db_path=db)
    client = _client(tmp_path, db)
    r = client.get("/api/admin/api-keys", headers=AUTH_HEADERS)
    rows = {x["key_id"]: x for x in r.json()["keys"]}
    assert rows[record["key_id"]]["status"] == "revoked"
    assert rows[record["key_id"]]["revoked_at"] is not None


def test_status_expired(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    _, record = create_key(
        "alice@x", ["reader"], actor="seed", db_path=db, expires_in_days=30
    )
    import sqlite3

    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    conn = sqlite3.connect(str(db))
    conn.execute(
        "UPDATE api_keys SET expires_at = ? WHERE key_id = ?",
        (past, record["key_id"]),
    )
    conn.commit()
    conn.close()
    client = _client(tmp_path, db)
    r = client.get("/api/admin/api-keys", headers=AUTH_HEADERS)
    rows = {x["key_id"]: x for x in r.json()["keys"]}
    assert rows[record["key_id"]]["status"] == "expired"


def test_empty_no_db_returns_empty(tmp_path: Path) -> None:
    client = _client(tmp_path, tmp_path / "does-not-exist.db")
    r = client.get("/api/admin/api-keys", headers=AUTH_HEADERS)
    assert r.status_code == 200
    assert r.json() == {"keys": [], "total": 0, "truncated": False}


def test_empty_none_db_returns_empty(tmp_path: Path) -> None:
    client = _client(tmp_path, None)
    r = client.get("/api/admin/api-keys", headers=AUTH_HEADERS)
    assert r.status_code == 200
    assert r.json() == {"keys": [], "total": 0, "truncated": False}


# Decision A36: an unreadable store is a 200 that says so, never "0 keys".


def _assert_unreadable(r: Any, db: Path) -> None:
    assert r.status_code == 200
    body = r.json()
    assert body["keys"] is None, "an unread store is not an empty list"
    assert body["total"] is None, "an unread store has no count, not 0"
    assert body["truncated"] is False
    assert body["error"].startswith("key store unreadable")
    assert "error ref" in body["error"]
    assert str(db) not in r.text


def test_corrupt_store_reports_unreadable_not_empty(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    db.write_bytes(b"this is not an sqlite database, just bytes " * 64)
    r = _client(tmp_path, db).get("/api/admin/api-keys", headers=AUTH_HEADERS)
    _assert_unreadable(r, db)


def test_store_path_that_is_a_directory_reports_unreadable(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    db.mkdir()
    r = _client(tmp_path, db).get("/api/admin/api-keys", headers=AUTH_HEADERS)
    _assert_unreadable(r, db)


def test_count_failure_alone_also_reports_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows that read but a count that did not is still an unknown total, never 0."""
    import novafabric.server.api_keys as api_keys_mod

    db = tmp_path / "registry.db"
    create_key("alice@x", ["reader"], actor="seed", db_path=db)

    def _boom(**_kwargs: Any) -> int:
        raise RuntimeError(f"database disk image is malformed: {db}")

    monkeypatch.setattr(api_keys_mod, "count_keys", _boom)
    r = _client(tmp_path, db).get("/api/admin/api-keys", headers=AUTH_HEADERS)
    _assert_unreadable(r, db)


def test_read_helper_raises_and_legacy_helper_stays_empty(tmp_path: Path) -> None:
    from novafabric.serve.routers.admin_keys import (
        KeyStoreUnreadableError,
        api_key_rows,
        read_api_key_rows,
    )

    db = tmp_path / "registry.db"
    db.write_bytes(b"not a database" * 100)
    with pytest.raises(KeyStoreUnreadableError):
        read_api_key_rows(db)
    # The report helper keeps its documented contract until it can say "unreadable".
    assert api_key_rows(db) == []
    # Missing is still simply empty for both.
    assert read_api_key_rows(tmp_path / "absent.db") == []



# Runs in a child interpreter where ``import jwt`` raises, as on a
# ``novafabric[serve]`` install (PyJWT ships with the ``server`` extra). A child
# keeps the module graph of this test process untouched.
_NO_JWT_CHILD = r"""
import json, sys
sys.modules["jwt"] = None  # any `import jwt` now raises ImportError
from pathlib import Path
from fastapi.testclient import TestClient
from novafabric.serve import reports
from novafabric.serve.app import create_app

db, capsules, token = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
client = TestClient(create_app(token=token, capsule_dir=capsules, db_path=db, static_dir=None))
r = client.get(
    "/api/admin/api-keys",
    headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"},
)
_, inventory = reports.report_api_key_inventory(db)
print(json.dumps({
    "status": r.status_code,
    "body": r.json(),
    "inventory": inventory,
    "jwt_loaded": isinstance(sys.modules.get("jwt"), type(sys)),
}))
"""


def test_serve_only_install_lists_real_keys_without_pyjwt(tmp_path: Path) -> None:
    """Without PyJWT the Admin view and the key-inventory report still list the
    keys a registry holds (one shared with a server deployment, say): never a
    500 and never a false empty list. Found by the live `nova serve` smoke."""
    db = tmp_path / "registry.db"
    create_key("alice@x", ["reader"], actor="seed", db_path=db)
    create_key("bob@x", ["admin"], actor="seed", db_path=db)
    capsules = tmp_path / "capsules"
    capsules.mkdir()
    env = {**os.environ, "NOVAFABRIC_HOME": str(tmp_path / "home")}
    env.pop("NOVAFABRIC_CAPSULE_DIR", None)

    proc = subprocess.run(  # noqa: S603 — fixed interpreter and script
        [sys.executable, "-c", _NO_JWT_CHILD, str(db), str(capsules), TOKEN],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])

    assert out["jwt_loaded"] is False  # the child really ran without PyJWT
    assert out["status"] == 200
    assert out["body"]["total"] == 2
    assert out["body"]["truncated"] is False
    assert sorted(k["owner"] for k in out["body"]["keys"]) == ["alice@x", "bob@x"]
    assert {k["status"] for k in out["body"]["keys"]} == {"active"}
    assert sorted(r["name_or_owner"] for r in out["inventory"]) == ["alice@x", "bob@x"]
