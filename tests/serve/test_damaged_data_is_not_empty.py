"""Damaged data is refused, never answered as an empty or a partial result."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from novafabric.serve.app import create_app

AUTH = {"Authorization": "Bearer " + "t" * 32}


def _client(root: Path, db_path: Path) -> tuple[TestClient, Path]:
    capsule = root / "capsules" / "run1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: run1\n")
    app = create_app(capsule_dir=capsule.parent, db_path=db_path, token="t" * 32)
    return TestClient(app, base_url="http://127.0.0.1"), capsule


def test_damaged_energy_receipts_are_not_reported_as_none(tmp_path: Path) -> None:
    client, capsule = _client(tmp_path, tmp_path / "registry.db")
    assert client.get("/api/runs/run1/energy", headers=AUTH).json()["receipts"] == []
    for damaged in ('{"trunc', '{"a": 1}\n'):
        (capsule / "energy-receipts.jsonl").write_text(damaged)
        response = client.get("/api/runs/run1/energy", headers=AUTH)
        assert response.status_code == 422
        assert "energy receipts file is damaged" in response.json()["detail"]


def test_damaged_database_is_named_not_a_bare_500(tmp_path: Path) -> None:
    routes = ("/api/runs", "/api/stats", "/api/assets", "/api/lineage/edges")
    healthy, _ = _client(tmp_path / "healthy", tmp_path / "healthy.db")
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database " * 200)
    damaged, _ = _client(tmp_path / "damaged", bad)
    for route in routes:
        assert healthy.get(route, headers=AUTH).status_code == 200, route
        response = damaged.get(route, headers=AUTH)
        assert response.status_code == 503, route
        assert "database file is damaged" in response.json()["detail"]
        assert str(tmp_path) not in response.text


def test_unanalysable_capsule_is_not_nothing_to_register(tmp_path: Path) -> None:
    client, capsule = _client(tmp_path, tmp_path / "registry.db")
    ok = client.get("/api/runs/suggest-register", headers=AUTH)
    assert ok.status_code == 200
    assert ok.json() == {"total_capsules_analyzed": 1, "suggestions": []}
    for damaged in ("[1, 2]\n", '{"trunc'):
        (capsule / "model-calls.jsonl").write_text(damaged)
        response = client.get("/api/runs/suggest-register", headers=AUTH)
        assert response.status_code == 422
        assert "no suggestions" in response.json()["detail"]
