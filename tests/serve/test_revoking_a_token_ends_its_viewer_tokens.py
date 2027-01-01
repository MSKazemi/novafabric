"""Revoking an issued token also revokes the topology-viewer tokens it asked for."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.auth import extract_bearer  # noqa: E402
from novafabric.serve.routers import topology_credential  # noqa: E402

SERVER_TOKEN = "server-token-abcdefghijklmnopqrstuvwxyz"
PARENT = "issued-admin-token-abcdefghijklmnopqrstuv"
OTHER = "another-admin-token-abcdefghijklmnopqrstu"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    (tmp_path / "capsules").mkdir()
    app = create_app(
        token=SERVER_TOKEN,
        capsule_dir=tmp_path / "capsules",
        db_path=None,
        topology_enabled=True,
    )
    return TestClient(app, base_url="http://127.0.0.1")


def _mint(client: TestClient, asker: str) -> str:
    response = client.post(
        "/api/topology/credential", headers={"Authorization": f"Bearer {asker}"}
    )
    assert response.status_code == 200, response.text
    return str(response.json()["token"])


def test_revoking_the_asker_revokes_what_it_asked_for_and_nothing_else(
    client: TestClient,
) -> None:
    parent = token_store.issue("ops", PARENT)
    token_store.issue("other", OTHER)
    mine = _mint(client, PARENT)
    theirs = _mint(client, OTHER)
    from_server = _mint(client, SERVER_TOKEN)

    response = client.delete(
        f"/api/admin/tokens/{parent['fingerprint']}",
        headers={"Authorization": f"Bearer {SERVER_TOKEN}"},
    )

    assert response.status_code == 200, response.text
    assert token_store.find_active(mine) is None
    assert token_store.find_active(theirs) is not None
    assert token_store.find_active(from_server) is not None


def test_a_child_cannot_be_issued_for_a_revoked_token(client: TestClient) -> None:
    parent = token_store.issue("ops", PARENT)
    token_store.revoke(parent["fingerprint"])

    with pytest.raises(token_store.ParentTokenRevoked):
        token_store.issue(
            "viewer", "child-token-abcdefghijklmnopqrstuvwxyz", "read",
            parent_digest=token_store.digest(PARENT),
        )


def test_a_revocation_during_the_mint_issues_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = token_store.issue("ops", PARENT)

    def revoke_then_read(header: str | None) -> str | None:
        token_store.revoke(parent["fingerprint"])  # after the request was accepted
        return extract_bearer(header)

    monkeypatch.setattr(topology_credential, "extract_bearer", revoke_then_read)

    response = client.post(
        "/api/topology/credential", headers={"Authorization": f"Bearer {PARENT}"}
    )

    assert response.status_code == 401, response.text
    assert [record["label"] for record in token_store.load()] == ["ops"]


def test_the_cascade_reaches_a_token_asked_for_by_a_child(client: TestClient) -> None:
    parent = token_store.issue("ops", PARENT)
    child = "child-token-abcdefghijklmnopqrstuvwxyz"
    grandchild = "grandchild-token-abcdefghijklmnopqrstuv"
    token_store.issue("a", child, "read", parent_digest=token_store.digest(PARENT))
    token_store.issue("b", grandchild, "read", parent_digest=token_store.digest(child))

    assert token_store.revoke(parent["fingerprint"]) is True
    assert token_store.find_active(child) is None
    assert token_store.find_active(grandchild) is None


@pytest.mark.parametrize("label", ["dashboard-link", "topology-viewer"])
def test_a_label_that_ending_all_sessions_revokes_by_cannot_be_issued(
    client: TestClient, label: str
) -> None:
    response = client.post(
        "/api/admin/tokens",
        json={"label": label, "confirmed": True},
        headers={"Authorization": f"Bearer {SERVER_TOKEN}"},
    )

    assert response.status_code == 422, response.text
    assert "reserved" in response.json()["detail"]
    assert token_store.load() == []
