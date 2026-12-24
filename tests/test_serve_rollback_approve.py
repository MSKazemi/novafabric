"""Tests for DD-3 (rollback endpoint) and DD-4 (approval endpoints)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from novafabric.serve import audit
from novafabric.serve.app import create_app

VALID_TOKEN = "dd3-dd4-test-token-1234567890"
HEADERS = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**HEADERS, "Authorization": f"Bearer {VALID_TOKEN}"}


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Path]]:
    capsule_dir = tmp_path / "runs"
    capsule_dir.mkdir()
    db = tmp_path / "registry.db"
    audit_path = tmp_path / "audit.jsonl"
    monkeypatch.setenv(audit.AUDIT_ENV, str(audit_path))
    yield {"capsule_dir": capsule_dir, "db": db, "audit": audit_path, "tmp": tmp_path}


@pytest.fixture
def client(env: dict[str, Path]) -> Iterator[TestClient]:
    app = create_app(
        token=VALID_TOKEN,
        capsule_dir=env["capsule_dir"],
        db_path=env["db"],
        static_dir=None,
    )
    with TestClient(app) as c:
        yield c


def _register_asset(client: TestClient, name: str, version: str, asset_type: str = "model") -> str:
    """Register an asset and return its id."""
    spec_yaml = f"""\
novafabric_spec_version: "1"
asset_type: {asset_type}
name: {name}
version: {version}
status: development
description: test asset
spec:
  framework: pytorch
  artifact_path: /tmp/{name}
"""
    res = client.post(
        "/api/assets",
        headers=AUTH_HEADERS,
        json={"spec_yaml": spec_yaml, "confirmed": True},
    )
    assert res.status_code == 200, res.text
    return res.json()["asset"]["id"]


def _promote_asset(client: TestClient, asset_id: str, to_status: str) -> None:
    res = client.post(
        f"/api/assets/{asset_id}/promote",
        headers=AUTH_HEADERS,
        json={"to_status": to_status, "confirmed": True, "force": True},
    )
    assert res.status_code == 200, res.text


# ============================================================
# DD-3: Rollback endpoint
# ============================================================


def test_rollback_requires_confirmation(client: TestClient) -> None:
    res = client.post(
        "/api/assets/some-asset/rollback",
        headers=AUTH_HEADERS,
        json={"reason": "test", "confirmed": False},
    )
    assert res.status_code == 400
    assert "confirmation required" in res.json()["detail"]


def test_rollback_unknown_asset_returns_409(client: TestClient) -> None:
    """An asset with no production version yields a 409 (RollbackError)."""
    res = client.post(
        "/api/assets/nonexistent-asset/rollback",
        headers=AUTH_HEADERS,
        json={"reason": "", "confirmed": True},
    )
    # No production version → RollbackError → 409
    assert res.status_code == 409


def test_rollback_requires_token(client: TestClient) -> None:
    res = client.post(
        "/api/assets/any-asset/rollback",
        headers=HEADERS,
        json={"confirmed": True},
    )
    assert res.status_code == 401


def test_rollback_success(client: TestClient, env: dict[str, Path]) -> None:
    """v1 then v2 went to production; rollback restores v1.

    Set up through the registry service (not raw SQL) so the status history
    records v1's time in production -- the evidence an ungated rollback needs
    (ADR-0312 D1).
    """
    from novafabric.registry.service import promote_asset
    from novafabric.spec.models import AssetStatus

    _register_asset(client, "rollback-model", "1.0.0")
    _register_asset(client, "rollback-model", "2.0.0")
    for version, status in (
        ("1.0.0", AssetStatus.production),
        ("2.0.0", AssetStatus.production),
    ):
        promote_asset("rollback-model", version, status, actor="owner", db_path=env["db"])

    # Rollback: v2 should be archived, v1 restored to production
    res = client.post(
        "/api/assets/rollback-model/rollback",
        headers=AUTH_HEADERS,
        json={"reason": "regression found", "confirmed": True},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True
    result = body["result"]
    assert result["archived_version"] == "2.0.0"
    assert result["restored_version"] == "1.0.0"
    assert "rollback_id" in result


def _rollback(client: TestClient, **body: object) -> Any:
    return client.post(
        "/api/assets/rollback-model/rollback",
        headers=AUTH_HEADERS,
        json={"confirmed": True, **body},
    )


def test_a_refused_automatic_rollback_lists_the_versions_that_can_be_named(
    client: TestClient, env: dict[str, Path]
) -> None:
    from novafabric.registry.service import get_asset, promote_asset
    from novafabric.spec.models import AssetStatus

    for version in ("1.0.0", "2.0.0", "3.0.0"):
        _register_asset(client, "rollback-model", version)
    for version, status in (
        ("1.0.0", AssetStatus.production),
        ("1.0.0", AssetStatus.archived),
        ("2.0.0", AssetStatus.production),
    ):
        promote_asset("rollback-model", version, status, actor="owner", db_path=env["db"])

    refused = _rollback(client)
    assert refused.status_code == 409, refused.text
    assert "an operator archived" in refused.json()["detail"]
    assert refused.json()["versions"] == [{"version": "1.0.0", "archived_by_operator": True}]

    # The gates of `nova rollback --to`: no policy allow, so not a version never in production.
    assert _rollback(client, to_version="3.0.0").status_code == 403
    assert _rollback(client, to_version="9.9.9").status_code == 404
    same = _rollback(client, to_version="2.0.0")
    assert (same.status_code, same.json()["versions"]) == (409, [])
    # Neither may be the automatic choice.
    assert _rollback(client, to_version="").status_code == 422
    assert _rollback(client, toVersion="1.0.0").status_code == 422
    assert get_asset("rollback-model", "2.0.0", db_path=env["db"])["status"] == "production"

    done = _rollback(client, to_version="1.0.0")
    assert done.status_code == 200, done.text
    assert done.json()["result"]["restored_version"] == "1.0.0"
    assert done.json()["result"]["gate"] == "previously_production"

    entries = [json.loads(line) for line in env["audit"].read_text().splitlines()]
    rollbacks = [e for e in entries if e["action"] == "rollback_asset"]
    assert [(e["args"].get("to_version"), e["result"]) for e in rollbacks] == [
        (None, "error"), ("3.0.0", "error"), ("9.9.9", "error"), ("2.0.0", "error"),
        ("1.0.0", "ok"),
    ]
    assert rollbacks[-1]["cli_equivalent"] == "nova rollback rollback-model --to 1.0.0"


def test_rollback_no_previous_version_returns_409(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A single production version with no history yields 409."""
    from novafabric.policy._models import PolicyDecision, PolicyInput

    class _AllowDirect:
        """ADR-0312: single-actor promotion into production needs an explicit allow."""

        def evaluate(self, input_: PolicyInput) -> PolicyDecision:
            return PolicyDecision(allow=True, reason="test allow", decision_id="t-1")

    monkeypatch.setattr(
        "novafabric.registry.service.get_policy_engine", lambda: _AllowDirect()
    )
    id_v1 = _register_asset(client, "solo-model", "1.0.0")
    _promote_asset(client, id_v1, "staging")
    _promote_asset(client, id_v1, "production")

    res = client.post(
        "/api/assets/solo-model/rollback",
        headers=AUTH_HEADERS,
        json={"confirmed": True},
    )
    # Only one version exists; rollback should fail with 409
    assert res.status_code == 409


# ============================================================
# DD-4: Approval endpoints
# ============================================================


def test_get_approvals_requires_token(client: TestClient) -> None:
    res = client.get("/api/assets/some-uuid/approvals", headers=HEADERS)
    assert res.status_code == 401


def test_get_approvals_unknown_asset_returns_empty(client: TestClient) -> None:
    """Unknown asset UUID → empty approvals list (not 404)."""
    res = client.get(
        "/api/assets/00000000-0000-0000-0000-000000000000/approvals",
        headers=AUTH_HEADERS,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["approvals"] == []
    assert body["supported"] is True


def test_get_approvals_empty_for_new_asset(client: TestClient) -> None:
    """A freshly registered asset has no approvals yet."""
    asset_id = _register_asset(client, "approval-model", "1.0.0")
    # Promote to pending_approval status (staging → pending_approval not directly available;
    # use staging as the closest available status for this test since the real
    # approve endpoint only accepts pending_approval)
    _promote_asset(client, asset_id, "staging")

    res = client.get(
        f"/api/assets/{asset_id}/approvals",
        headers=AUTH_HEADERS,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["asset_id"] == asset_id
    assert body["approvals"] == []
    assert body["required"] == 1
    assert body["supported"] is True


def test_approve_requires_confirmation(client: TestClient) -> None:
    res = client.post(
        "/api/assets/some-uuid/approve",
        headers=AUTH_HEADERS,
        json={"role": "reviewer", "confirmed": False},
    )
    assert res.status_code == 400
    assert "confirmation required" in res.json()["detail"]


def test_approve_requires_token(client: TestClient) -> None:
    res = client.post(
        "/api/assets/some-uuid/approve",
        headers=HEADERS,
        json={"role": "reviewer", "confirmed": True},
    )
    assert res.status_code == 401


def test_approve_unknown_asset_returns_404(client: TestClient) -> None:
    res = client.post(
        "/api/assets/00000000-0000-0000-0000-000000000000/approve",
        headers=AUTH_HEADERS,
        json={"role": "reviewer", "confirmed": True},
    )
    assert res.status_code == 404


def test_approve_wrong_status_returns_409(client: TestClient) -> None:
    """approve_asset() requires pending_approval status; staging returns 409."""
    asset_id = _register_asset(client, "staging-model", "1.0.0")
    _promote_asset(client, asset_id, "staging")

    res = client.post(
        f"/api/assets/{asset_id}/approve",
        headers=AUTH_HEADERS,
        json={"role": "reviewer", "confirmed": True},
    )
    assert res.status_code == 409


def test_approve_success_and_list(client: TestClient, env: dict[str, Path]) -> None:
    """Full round-trip: register → promote to pending_approval → approve → list."""
    from novafabric.registry.store import get_connection, init_schema
    from novafabric.spec.models import AssetStatus

    asset_id = _register_asset(client, "pending-model", "1.0.0")

    # Manually set the asset to pending_approval status (the status needed for approve)
    conn = get_connection(env["db"])
    init_schema(conn)
    conn.execute(
        "UPDATE assets SET status = ? WHERE id = ?",
        (AssetStatus.pending_approval.value, asset_id),
    )
    conn.commit()
    conn.close()

    # Record an approval
    res = client.post(
        f"/api/assets/{asset_id}/approve",
        headers=AUTH_HEADERS,
        json={"role": "security", "actor": "alice", "note": "LGTM", "confirmed": True},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True
    assert body["role"] == "security"

    # List approvals — should show the one we just recorded
    res2 = client.get(
        f"/api/assets/{asset_id}/approvals",
        headers=AUTH_HEADERS,
    )
    assert res2.status_code == 200
    body2 = res2.json()
    assert len(body2["approvals"]) == 1
    ap = body2["approvals"][0]
    assert ap["actor"] == "alice"
    assert ap["note"] == "LGTM"
    assert "approved_at" in ap


def test_hash_chained_approve_entry_names_the_credential_not_the_body_actor(
    client: TestClient, env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review serve-07: any token holder could record "bob approved" in the evidence log.

    The body's ``actor`` stays the display label (the approvals list), but the
    hash-chained APPROVE entry is attributed to the authenticated credential and
    records the label only as a claim.
    """
    import json

    from novafabric.registry.store import get_connection, init_schema
    from novafabric.spec.models import AssetStatus

    chain = env["tmp"] / "chain.jsonl"
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(chain))
    asset_id = _register_asset(client, "approve-actor-model", "1.0.0")
    conn = get_connection(env["db"])
    init_schema(conn)
    conn.execute(
        "UPDATE assets SET status = ? WHERE id = ?", (AssetStatus.pending_approval.value, asset_id)
    )
    conn.commit()
    conn.close()

    res = client.post(
        f"/api/assets/{asset_id}/approve",
        headers=AUTH_HEADERS,
        json={"role": "security", "actor": "bob", "confirmed": True},
    )
    assert res.status_code == 200, res.text
    entries = [json.loads(line) for line in chain.read_text().splitlines() if line.strip()]
    (approve,) = [e for e in entries if e["event_type"] == "approve"]
    assert approve["actor"].startswith("serve:") and approve["actor"] != "bob"
    assert approve["details"]["approver_label"] == "bob"
