"""An API key owned by ``svc:<name>`` ends when that service account is disabled.

The offline-token path already read the account's disabled flag; an API key
carries its own roles and did not.
"""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import workspace_store  # noqa: E402
from novafabric.server.api_keys import create_key  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402


def test_disabling_a_service_account_refuses_its_api_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    db = tmp_path / "t.db"
    client = TestClient(
        create_app(ServerConfig(db_path=str(db))), raise_server_exceptions=False
    )

    def status(owner_key: str) -> int:
        return client.get(
            "/v0/assets", headers={"Authorization": f"Bearer {owner_key}"}
        ).status_code

    account = workspace_store.create_service_account("ci-bot", "", "admin", db_path=db)
    mine, _ = create_key("svc:ci-bot", ["reader"], actor="admin", db_path=db)
    # A svc: owner with no account record is a documented, self-contained key.
    unregistered, _ = create_key("svc:other", ["reader"], actor="admin", db_path=db)
    assert status(mine) == 200

    workspace_store.disable_service_account(account["id"], db_path=db)

    assert status(mine) == 401
    assert status(unregistered) == 200
