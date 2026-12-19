"""``GET /api/assets`` carries each asset's eval-result count.

The dashboard Registry page takes the count from the list, so a page load does
not have to read every asset's detail.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-asset-list-summary"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    db = tmp_path / "registry.db"
    conn = get_connection(db)
    init_schema(conn)
    for asset_id, created in (("no-evals", "2026-01-01"), ("three-evals", "2026-01-02")):
        conn.execute(
            "INSERT INTO assets (id, name, version, asset_type, status, spec_json,"
            " created_at) VALUES (?, ?, '1', 'agent', 'development', '{}', ?)",
            (asset_id, asset_id, created),
        )
    for i, passed in enumerate((1, 0, 1)):
        conn.execute(
            "INSERT INTO eval_results (id, asset_id, suite_name, passed, score_json,"
            " run_at) VALUES (?, 'three-evals', 'suite', ?, '1.0', ?)",
            (f"e{i}", passed, f"2026-01-0{i + 1}"),
        )
    conn.commit()
    conn.close()
    runs = tmp_path / "runs"
    runs.mkdir()
    return TestClient(create_app(token=TOKEN, capsule_dir=runs, db_path=db, static_dir=None))


def _assets(client: TestClient, **params: int) -> list[dict[str, object]]:
    response = client.get("/api/assets", params=params, headers=HEADERS)
    assert response.status_code == 200
    return response.json()["assets"]


def test_list_carries_the_eval_result_count(client: TestClient) -> None:
    counts = {a["id"]: a["eval_results_total"] for a in _assets(client)}
    assert counts == {"three-evals": 3, "no-evals": 0}


def test_the_count_follows_its_asset_across_pages(client: TestClient) -> None:
    (second,) = _assets(client, limit=1, offset=1)
    assert (second["id"], second["eval_results_total"]) == ("no-evals", 0)
