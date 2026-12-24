"""Of two eval results with one ``run_at``, every display shows the one stored last."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from novafabric.registry.store import get_connection, init_schema
from novafabric.serve.app import create_app
from novafabric.serve.reports import report_eval_regression, report_release_comparison

AT = "2026-05-12T10:00:00+00:00"


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "registry.db"
    conn = get_connection(path)
    init_schema(conn)
    conn.execute(
        "INSERT INTO assets (id, name, version, asset_type, status, created_at, spec_json) "
        "VALUES ('a1', 'bot', '1.0.0', 'agent', 'staging', ?, '{}')",
        (AT,),
    )
    # An old pass, then a newer failure; the ids sort the other way round.
    for row_id, passed, score, version in (
        ("z", 1, 0.9, "vB"), ("a", 0, 0.1, "vB"), ("m", 1, 0.8, "vA"),
    ):
        conn.execute(
            "INSERT INTO eval_results (id, asset_id, suite_name, passed, score_json, run_at) "
            "VALUES (?, ?, 'smoke', ?, ?, ?)",
            (
                row_id, "a1" if version == "vB" else "a0", passed,
                json.dumps({"score": score, "novafabric_version": version}), AT,
            ),
        )
    conn.commit()
    conn.close()
    return path


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("/api/assets/a1?eval_limit=1", "eval_results"),
        ("/api/assets/a1/eval-history?limit=1", "history"),
        ("/api/assets/bot/1.0.0?eval_limit=1", "eval_results"),
    ],
)
def test_the_newer_failure_is_shown_by_the_api(
    db: Path, tmp_path: Path, url: str, key: str
) -> None:
    app = create_app(token="tok", capsule_dir=tmp_path, db_path=db)
    client = TestClient(app, base_url="http://localhost")

    response = client.get(url, headers={"Authorization": "Bearer tok"})

    assert response.status_code == 200
    assert [r["passed"] for r in response.json()[key]] == [False]


def test_the_newer_failure_comes_first_in_the_regression_report(db: Path) -> None:
    _, rows = report_eval_regression(db)

    assert [(r["passed"], r["score"]) for r in rows] == [(True, 0.8), (False, 0.1), (True, 0.9)]


def test_the_release_comparison_scores_the_newer_failure(db: Path) -> None:
    _, [row] = report_release_comparison(db, "vA", "vB")

    assert (row["score_a"], row["score_b"], row["regression"]) == (0.8, 0.1, True)
