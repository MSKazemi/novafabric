"""``POST /api/runs/{run_id}/redact`` changes nothing under a legal hold or WORM lock."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    capsule = tmp_path / "runs" / "run-1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: run-1\n")
    (capsule / "trace.jsonl").write_text(json.dumps({"k": "AKIA" + "ABCDEFGHIJKLMNOP"}) + "\n")
    return capsule


def _snapshot(cap: Path) -> dict[str, bytes]:
    return {str(p.relative_to(cap)): p.read_bytes() for p in cap.rglob("*") if p.is_file()}


def _post(tmp_path: Path, cap: Path):  # type: ignore[no-untyped-def]
    app = create_app(
        token=TOKEN, capsule_dir=cap.parent, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as client:
        return client.post("/api/runs/run-1/redact", headers=HEADERS, json={"confirmed": True})


def test_a_hold_answers_409_and_nothing_is_written(tmp_path: Path, cap: Path) -> None:
    from novafabric.retention.holds import place_hold

    placed = place_hold("other", "case 1", actor="t")
    before = _snapshot(cap)
    response = _post(tmp_path, cap)
    assert response.status_code == 409, response.text
    assert placed.hold_id in response.json()["detail"]
    assert _snapshot(cap) == before


def test_a_hold_beside_the_served_store_counts(tmp_path: Path, cap: Path) -> None:
    ledger = tmp_path / "registries" / "old" / "holds.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("{broken\n")
    before = _snapshot(cap)
    assert _post(tmp_path, cap).status_code == 409
    assert _snapshot(cap) == before


def test_an_unreadable_worm_database_answers_409_without_its_path(
    tmp_path: Path, cap: Path
) -> None:
    registry = tmp_path / "nf" / "registries" / "r"
    registry.mkdir(parents=True)
    (registry / "worm.db").write_bytes(b"not a database, whatever its name says")
    before = _snapshot(cap)
    response = _post(tmp_path, cap)
    assert response.status_code == 409, response.text
    assert "WORM database" in response.json()["detail"]
    assert str(tmp_path) not in response.text
    assert _snapshot(cap) == before


def test_without_a_limit_the_run_is_redacted(tmp_path: Path, cap: Path) -> None:
    assert _post(tmp_path, cap).status_code == 200
    assert "AKIA" not in (cap / "trace.jsonl").read_text()
