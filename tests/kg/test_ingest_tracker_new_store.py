"""A new knowledge-graph store holds no capsule, whatever the tracker beside it says."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("kuzu")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.kg.ingest_tracker import IngestTracker  # noqa: E402
from novafabric.kg.store import KGStore  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "kg-tracker-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
CALL = (
    '{"model_call_id": "m1", '
    '"parent_span_id": "agent-span", "gen_ai.system": "openai", '
    '"gen_ai.request.model": "gpt-4o"}\n'
)


def test_only_creating_a_store_empties_the_tracker(tmp_path: Path) -> None:
    tracker = IngestTracker(tmp_path / "ingest_tracker.db")
    tracker.mark("stale")
    KGStore(tmp_path / "nova_kg.kuzu").close()
    assert tracker.count() == 0
    tracker.mark("current")
    KGStore(tmp_path / "nova_kg.kuzu").close()
    assert tracker.all_paths() == ["current"]
    tracker.close()


def test_ingest_all_rebuilds_a_deleted_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kg = tmp_path / "kg" / "nova_kg.kuzu"
    monkeypatch.setenv("NOVA_KG_PATH", str(kg))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    capsule = tmp_path / "runs" / "one"
    capsule.mkdir(parents=True)
    (capsule / "model-calls.jsonl").write_text(CALL)
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "r.db")
    )

    def ingest_all() -> tuple[int, int]:
        body = client.post("/api/kg/ingest-all", headers=HEADERS, json={}).json()
        assert body["ok"] is True, body
        return body["newly_ingested"], body["skipped"]

    assert ingest_all() == (1, 0)
    assert ingest_all() == (0, 1)
    for part in kg.parent.glob("nova_kg.kuzu*"):
        part.unlink()
    assert ingest_all() == (1, 0)
