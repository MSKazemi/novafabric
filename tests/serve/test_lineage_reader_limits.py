"""ADR-0339 read limits on the routes that load one run's ``lineage.jsonl`` whole.

``POST /api/kg/{detect,attack-path,blast-radius}`` and
``GET /api/lineage/{run_id}/emit-openlineage``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.diff_limits import ENV_MAX_DIFF_BYTES  # noqa: E402

TOKEN = "lineage-limit-token-0123456789abcdefABCD"
AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
LIMIT = 10_000
RUN = "run-x"

_KG_REQUESTS: list[tuple[str, dict[str, Any]]] = [
    ("/api/kg/detect", {}),
    ("/api/kg/attack-path", {"from_entity": "run:a", "to_entity": "dataset:d"}),
    ("/api/kg/blast-radius", {"entity": "run:a"}),
]


def _client(tmp_path: Path, edges: int) -> TestClient:
    run = tmp_path / "runs" / RUN
    run.mkdir(parents=True)
    (run / "capsule.yaml").write_text(
        f"run_id: {RUN}\ncommand: [python]\nexit_code: 0\n"
        "created_at: '2026-07-02T14:00:00Z'\nfinished_at: '2026-07-02T14:00:01Z'\n",
        encoding="utf-8",
    )
    edge = {
        "edge_type": "consumed",
        "source": {"kind": "run", "ref": RUN},
        "target": {"kind": "dataset", "ref": "dataset:d", "asset_ref": "d"},
        "created_at": "2026-07-02T14:00:00Z",
        "capsule_run_id": RUN,
    }
    (run / "lineage.jsonl").write_text(f"{json.dumps(edge)}\n" * edges, encoding="utf-8")
    app = create_app(
        capsule_dir=run.parent,
        token=TOKEN,
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    return TestClient(app)


def test_kg_and_openlineage_refuse_lineage_over_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_MAX_DIFF_BYTES, str(LIMIT))
    client = _client(tmp_path, edges=200)
    answers = [
        client.post(path, json={"capsule_path": RUN, **body}, headers=AUTH)
        for path, body in _KG_REQUESTS
    ]
    answers.append(client.get(f"/api/lineage/{RUN}/emit-openlineage", headers=AUTH))
    for answer in answers:
        assert answer.status_code == 413, answer.text
        assert "lineage.jsonl is over the API bytes limit" in answer.json()["detail"]


def test_lineage_within_the_limit_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_MAX_DIFF_BYTES, str(LIMIT))
    client = _client(tmp_path, edges=3)
    detect = client.post("/api/kg/detect", json={"capsule_path": RUN}, headers=AUTH)
    assert detect.status_code == 200, detect.text
    assert detect.json()["count"] > 0
    events = client.get(f"/api/lineage/{RUN}/emit-openlineage", headers=AUTH)
    assert events.status_code == 200, events.text
    assert events.json()["ok"] is True


def test_a_local_server_with_no_limit_set_reads_it_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_MAX_DIFF_BYTES, raising=False)
    client = _client(tmp_path, edges=200)
    detect = client.post("/api/kg/detect", json={"capsule_path": RUN}, headers=AUTH)
    assert detect.status_code == 200, detect.text
