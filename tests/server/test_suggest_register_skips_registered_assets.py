"""``GET /v0/runs/suggest-register`` skips registered assets on a default-config server.

The route passed the server's ``db_path`` dependency straight to
``SuggestionEngine.analyze_recent``. With ``server.db_path`` unset that value is
``None`` — "use the default registry" everywhere else — but the engine reads
``None`` as "do not filter", so a server on the default registry kept
suggesting assets it had just registered through ``POST /v0/assets``. The
response's ``total_capsules_analyzed`` also echoed ``capsule_limit`` instead of
the number of capsules read.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

_MODEL_CALL = {
    "gen_ai.system": "openai",
    "gen_ai.request.model": "gpt-4o",
    "gen_ai.response.model": "gpt-4o",
}


def _write_capsule(store: Path, run_id: str) -> None:
    cdir = store / run_id
    cdir.mkdir(parents=True)
    (cdir / "model-calls.jsonl").write_text(json.dumps(_MODEL_CALL) + "\n")
    (cdir / "tool-calls.jsonl").write_text("")
    manifest = {
        "run_id": run_id,
        "schema_version": "0.1.0",
        "command": ["python", "a.py"],
        "exit_code": 0,
        "status": "success",
    }
    (cdir / "capsule.yaml").write_text(yaml.safe_dump(manifest))


def _client(cfg: ServerConfig, store: Path) -> TestClient:
    from novafabric.server import deps

    app = create_app(cfg)
    app.dependency_overrides[deps.get_capsule_dir] = lambda: store
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def store(tmp_path: Path) -> Path:
    path = tmp_path / "runs"
    path.mkdir()
    _write_capsule(path, "01SUGG00000000000000000001")
    return path


def _model_suggestions(client: TestClient) -> list[dict[str, Any]]:
    resp = client.get("/v0/runs/suggest-register")
    assert resp.status_code == 200, resp.text
    return [s for s in resp.json()["suggestions"] if s["asset_type"] == "model"]


def _register_model(client: TestClient, name: str) -> None:
    spec = (
        'novafabric_spec_version: "0.1"\n'
        "asset_type: model\n"
        f"name: {name}\n"
        'version: "1.0.0"\n'
        "status: development\n"
        "spec:\n"
        "  framework: pytorch\n"
        "  artifact_path: /tmp/model.pt\n"
    )
    resp = client.post("/v0/assets", json={"spec_yaml": spec})
    assert resp.status_code == 201, resp.text


def _assert_registered_model_is_skipped(client: TestClient) -> None:
    before = _model_suggestions(client)
    assert len(before) == 1, before
    _register_model(client, before[0]["detected_name"])
    assert _model_suggestions(client) == []


def test_default_registry_server_skips_a_registered_model(store: Path) -> None:
    """No ``db_path`` configured: registration and the filter share the default registry."""
    client = _client(ServerConfig(insecure_no_auth=True), store)
    _assert_registered_model_is_skipped(client)


def test_configured_registry_server_skips_a_registered_model(
    store: Path, tmp_path: Path
) -> None:
    cfg = ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
    _assert_registered_model_is_skipped(_client(cfg, store))


class TestTotalCapsulesAnalyzed:
    def test_counts_the_capsules_read_not_the_limit(self, store: Path) -> None:
        client = _client(ServerConfig(insecure_no_auth=True), store)
        resp = client.get("/v0/runs/suggest-register", params={"capsule_limit": 10})
        assert resp.status_code == 200, resp.text
        assert resp.json()["total_capsules_analyzed"] == 1

    def test_is_capped_by_the_limit(self, store: Path) -> None:
        for n in (2, 3):
            _write_capsule(store, f"01SUGG0000000000000000000{n}")
        client = _client(ServerConfig(insecure_no_auth=True), store)
        resp = client.get("/v0/runs/suggest-register", params={"capsule_limit": 2})
        assert resp.status_code == 200, resp.text
        assert resp.json()["total_capsules_analyzed"] == 2

    def test_an_empty_store_analyzes_nothing(self, tmp_path: Path) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        client = _client(ServerConfig(insecure_no_auth=True), empty)
        resp = client.get("/v0/runs/suggest-register")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"total_capsules_analyzed": 0, "suggestions": []}
