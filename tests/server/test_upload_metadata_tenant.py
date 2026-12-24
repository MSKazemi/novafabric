"""Which tenant ``POST /v0/capsules`` registers a run under.

The upload route writes to the MetadataStore only when the auth context carries a
``tenant_id``, and no credential the server accepts carries one (ADR-0271,
proposed). Until that is decided the server registers nothing rather than invent
a tenant; the server admin guide says so. A change that gives credentials a
tenant has to update both, and the delete routes with them.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from novafabric.metadata_store.sqlite import SQLiteMetadataStore
from novafabric.server import api_keys, deps, offline_tokens
from novafabric.server.app import create_app
from novafabric.server.auth import AuthContext, verify_token
from novafabric.server.config import ServerConfig
from novafabric.server.routes import capsules as capsules_routes

_LOCAL_TOKEN = "local-" + "token-for-this-test"


class _Server:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("NOVAFABRIC_HOME", str(root / "home"))
        with pytest.warns(UserWarning):
            self.store = SQLiteMetadataStore(db_path=root / "metadata.db")
        self.store.bootstrap()
        self.registered: list[tuple[UUID, UUID]] = []
        register = self.store.register_run

        def _record(run_id: UUID, tenant_id: UUID, **fields: Any) -> None:
            self.registered.append((run_id, tenant_id))
            register(run_id, tenant_id, **fields)

        monkeypatch.setattr(self.store, "register_run", _record)
        monkeypatch.setattr(capsules_routes, "get_metadata_store_dep", lambda: self.store)

        self.db_path = root / "registry.db"
        self.private_key, public_key = offline_tokens.generate_keypair(root / "offline.key")
        self.app = create_app(
            ServerConfig(
                db_path=str(self.db_path),
                offline_key_path=str(public_key),
                local_token=_LOCAL_TOKEN,
            )
        )
        capsule_dir = root / "capsules"
        capsule_dir.mkdir()
        self.app.dependency_overrides[deps.get_capsule_dir] = lambda: capsule_dir
        self.client = TestClient(self.app, base_url="http://127.0.0.1")

    def upload(self, token: str | None = None) -> UUID:
        run_id = uuid4()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "capsule.yaml",
                yaml.safe_dump(
                    {
                        "schema_version": "0.1.0",
                        "run_id": str(run_id),
                        "status": "success",
                        "created_at": "2026-04-15T10:00:00+00:00",
                    }
                ),
            )
            archive.writestr("trace.jsonl", "")
        response = self.client.post(
            "/v0/capsules",
            files={"capsule": ("c.zip", buffer.getvalue(), "application/zip")},
            headers={"Authorization": f"Bearer {token}"} if token else {},
        )
        assert response.status_code == 201, response.text
        return run_id


def test_no_server_credential_registers_a_run_under_a_guessed_tenant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _Server(tmp_path, monkeypatch)
    api_key, _ = api_keys.create_key("ci", ["writer"], actor="ci", db_path=server.db_path)
    bound_key, _ = api_keys.create_key(
        "ci", ["writer"], actor="ci", workspace="default", db_path=server.db_path
    )
    offline = offline_tokens.issue_token("ci", ["writer"], 1, server.private_key)

    for token in (_LOCAL_TOKEN, api_key, bound_key, offline):
        server.upload(token)

    assert server.registered == []


def test_a_tenant_bearing_caller_registers_the_run_under_that_tenant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No shipped credential does this; the context stands in for one that would."""

    @dataclass
    class _TenantAuth(AuthContext):
        tenant_id: str | None = None

    server = _Server(tmp_path, monkeypatch)
    tenant = uuid4()
    server.app.dependency_overrides[verify_token] = lambda: _TenantAuth(
        subject="writer@example.com", roles=["writer"], tenant_id=str(tenant)
    )

    run_id = server.upload()

    assert server.registered == [(run_id, tenant)]
    assert server.store.lookup_run(run_id, tenant) is not None
    assert server.store.lookup_run(run_id, uuid4()) is None
