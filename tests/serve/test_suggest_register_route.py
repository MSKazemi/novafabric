"""``GET /api/runs/suggest-register``: what it counts and what it skips."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app

TOKEN = "testtoken"
AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def _write_capsule(store: Path, run_id: str) -> None:
    cdir = store / run_id
    cdir.mkdir(parents=True)
    call = {"gen_ai.system": "openai", "gen_ai.request.model": "gpt-4o"}
    (cdir / "model-calls.jsonl").write_text(json.dumps(call) + "\n")
    (cdir / "capsule.yaml").write_text(yaml.safe_dump({"run_id": run_id}))


def _get(store: Path, db_path: Path | None, **params: int) -> dict:
    app = create_app(token=TOKEN, capsule_dir=store, db_path=db_path, static_dir=None)
    r = TestClient(app).get("/api/runs/suggest-register", params=params, headers=AUTH)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize(("limit", "analyzed"), [(10, 2), (1, 1)])
def test_total_is_the_number_of_capsules_read(
    tmp_path: Path, limit: int, analyzed: int
) -> None:
    store = tmp_path / "runs"
    for run_id in ("r1", "r2"):
        _write_capsule(store, run_id)
    body = _get(store, tmp_path / "registry.db", capsule_limit=limit)
    assert body["total_capsules_analyzed"] == analyzed


def test_a_model_in_the_default_registry_is_not_suggested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "default-registry.db"))
    store = tmp_path / "runs"
    _write_capsule(store, "r1")
    before = _get(store, None)["suggestions"]
    assert len(before) == 1, before
    spec = {
        "novafabric_spec_version": "0.1",
        "asset_type": "model",
        "name": before[0]["detected_name"],
        "version": "1.0.0",
        "status": "development",
        "spec": {"framework": "pytorch", "artifact_path": "/tmp/model.pt"},
    }
    app = create_app(token=TOKEN, capsule_dir=store, db_path=None, static_dir=None)
    r = TestClient(app).post(
        "/api/assets/register-from-yaml",
        json={"spec_yaml": yaml.safe_dump(spec)},
        headers=AUTH,
    )
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert _get(store, None)["suggestions"] == []
