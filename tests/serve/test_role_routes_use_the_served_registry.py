"""The dashboard role routes read and write the registry ``nova serve`` was given.

They used the default registry whatever ``--db-path`` said, so a revoke answered 200
while the served file still granted the role.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric._command_line import nova_command  # noqa: E402
from novafabric.registry.store import get_db_path  # noqa: E402
from novafabric.serve import audit  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.server import config as server_config  # noqa: E402
from novafabric.server import rbac_store, workspace_store  # noqa: E402

TOKEN = "test-token-served-registry"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def _own_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(server_config, "_DEFAULT_CONFIG_PATH", tmp_path / "server.yaml")
    monkeypatch.delenv("NOVA_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("NOVA_OIDC_CLIENT_ID", raising=False)


def _client(tmp_path: Path, db_path: Path | None) -> TestClient:
    return TestClient(create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=db_path))


def test_the_three_routes_use_the_served_registry(tmp_path: Path) -> None:
    served = tmp_path / "served.db"
    rbac_store.assign_role("kept@example.com", "admin", "test")  # the default registry
    rbac_store.assign_role("alice@example.com", "writer", "test")
    client = _client(tmp_path, served)

    body = {"subject": "alice@example.com", "role": "writer"}
    assert client.post("/api/admin/roles", headers=HEADERS, json=body).status_code == 201
    listed = client.get("/api/admin/roles", headers=HEADERS).json()["roles"]
    assert [row["subject"] for row in listed] == ["alice@example.com"]

    answer = client.delete("/api/admin/roles/alice@example.com/writer", headers=HEADERS)
    assert answer.status_code == 200
    assert rbac_store.get_roles("alice@example.com", db_path=served) == []
    assert rbac_store.get_roles("alice@example.com") == ["writer"]  # untouched


def test_a_role_only_the_default_registry_holds_is_not_found(tmp_path: Path) -> None:
    rbac_store.assign_role("alice@example.com", "writer", "test")
    client = _client(tmp_path, tmp_path / "served.db")
    answer = client.delete("/api/admin/roles/alice@example.com/writer", headers=HEADERS)
    assert answer.status_code == 404
    assert rbac_store.get_roles("alice@example.com") == ["writer"]


def test_without_a_database_path_the_default_registry_is_used(tmp_path: Path) -> None:
    client = _client(tmp_path, None)
    body = {"subject": "alice@example.com", "role": "writer"}
    assert client.post("/api/admin/roles", headers=HEADERS, json=body).status_code == 201
    assert rbac_store.get_roles("alice@example.com") == ["writer"]


@pytest.mark.parametrize("served_is_default", [True, False])
def test_the_recorded_command_names_the_registry_only_when_it_must(
    tmp_path: Path, served_is_default: bool
) -> None:
    served = get_db_path() if served_is_default else tmp_path / "served.db"
    client = _client(tmp_path, served)
    body = {"subject": "alice@example.com", "role": "writer"}
    assert client.post("/api/admin/roles", headers=HEADERS, json=body).status_code == 201

    entries, _ = audit.read_recent_tail(10, action="assign_role")
    options = [] if served_is_default else [("--db-path", served)]
    assert entries[0]["cli_equivalent"] == nova_command(
        "nova server assign-role", "alice@example.com", "writer", options=options
    )


def test_a_server_config_naming_another_registry_makes_the_command_name_this_one(
    tmp_path: Path,
) -> None:
    (tmp_path / "server.yaml").write_text(f"db_path: {tmp_path / 'server.db'}\n")
    client = _client(tmp_path, get_db_path())
    body = {"subject": "alice@example.com", "role": "writer"}
    assert client.post("/api/admin/roles", headers=HEADERS, json=body).status_code == 201

    entries, _ = audit.read_recent_tail(10, action="assign_role")
    assert entries[0]["cli_equivalent"] == nova_command(
        "nova server assign-role",
        "alice@example.com",
        "writer",
        options=[("--db-path", get_db_path())],
    )


def test_rows_are_in_force_only_once_the_workspace_model_is_in_use(tmp_path: Path) -> None:
    served = tmp_path / "served.db"
    rbac_store.assign_role("alice@example.com", "writer", "test", db_path=served)
    client = _client(tmp_path, served)

    dormant = client.get("/api/admin/roles", headers=HEADERS).json()
    assert [row["effective_now"] for row in dormant["roles"]] == [False]
    assert workspace_store.NOT_IN_FORCE_EXPLANATION in dormant["message"]

    org = workspace_store.create_org("acme", "Acme", "admin@example.com", db_path=served)
    workspace_store.add_membership(
        "bob@example.com", "org", org["id"], "reader", "test", db_path=served
    )
    live = client.get("/api/admin/roles", headers=HEADERS).json()
    assert [row["effective_now"] for row in live["roles"]] == [True]
    assert "not in force" not in live["message"]


def test_listing_roles_does_not_create_a_registry(tmp_path: Path) -> None:
    served = tmp_path / "absent" / "served.db"
    client = _client(tmp_path, served)
    answer = client.get("/api/admin/roles", headers=HEADERS)
    assert answer.status_code == 200
    assert answer.json()["roles"] == []
    assert not served.exists()
