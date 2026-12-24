"""The store the dashboard performance measurement runs on holds what it claims."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip("fastapi")

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
TOKEN = "perf-" + "seed-token"
H = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def _script() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts" / "seed_dashboard_perf_store.py"
    spec = importlib.util.spec_from_file_location("seed_dashboard_perf_store", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_served_store_answers_with_the_seeded_sizes(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    script = _script()
    home = tmp_path / "home"
    written = script.seed(home, runs=300, events=50, lineage_nodes=40, now=NOW)
    assert written == {
        "indexed_runs": 300 + 2 + script.SMALL_RUNS,
        "lineage_nodes": 40,
        "lineage_edges": 20,
        "capsules": 2 + script.SMALL_RUNS,
    }

    app = create_app(
        token=TOKEN, capsule_dir=home / "capsules", db_path=home / "registry.db", static_dir=None
    )
    with TestClient(app) as client:
        def get(url: str) -> dict:
            response = client.get(url, headers=H)
            assert response.status_code == 200, f"{url}: {response.text[:200]}"
            return response.json()

        # The index-only rows stay listed: starting a server drops none of them.
        page = get("/api/runs/search?limit=50")
        assert page["total_approx"] == written["indexed_runs"]
        assert page["items"][0]["run_id"] == "perf-large-a"
        found = get("/api/runs/search?q=case%3D0000123")
        assert [r["run_id"] for r in found["items"]] == ["run-0000123"]
        newest_failure = get("/api/runs/search?status=failure&limit=1")["items"][0]
        assert newest_failure["run_id"] == "run-0000000"

        detail = get("/api/runs/perf-large-a")
        assert (len(detail["model_calls"]), len(detail["tool_calls"])) == (30, 20)
        assert len(detail["trace"]) == 1
        assert get("/api/diff?run_a=perf-large-a&run_b=perf-small-00")["has_changes"] is True
        edges = get("/api/lineage/edges?limit=5000")
        assert (edges["total"], edges["truncated"]) == (20, False)
        assert len({ref for e in edges["edges"] for ref in (e["source"], e["target"])}) == 40


def test_the_graph_has_the_asked_number_of_nodes_and_linked_clusters(tmp_path: Path) -> None:
    script = _script()
    script.seed(tmp_path, graph_nodes=200, now=NOW)
    calls = {
        cap.name: [json.loads(line)["gen_ai.request.model"]
                   for line in (cap / "model-calls.jsonl").read_text().splitlines()]
        for cap in (tmp_path / "capsules").iterdir()
    }
    models = {m for called in calls.values() for m in called}
    assert len(calls) + len(models) == 200
    assert any(len(set(called)) == 2 for called in calls.values())


def test_a_home_with_data_is_refused_and_left_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _script()
    kept = tmp_path / "capsules" / "run-mine"
    kept.mkdir(parents=True)
    assert script.main(["--home", str(tmp_path), "--runs", "5"]) == 2
    assert "already holds" in capsys.readouterr().err
    assert [p.name for p in tmp_path.rglob("*")] == ["capsules", "run-mine"]
