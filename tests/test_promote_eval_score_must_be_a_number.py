"""A recorded eval score that is not a finite number never counts toward a pass.

The built-in gate is ``eval_score >= 0.90``.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from test_promote_significance_gate import _allow_engine, _register_agent

from novafabric.registry.service import _latest_eval_score, promote_asset
from novafabric.registry.store import get_connection
from novafabric.spec.models import AssetStatus


def _seed(tmp_db: Path, asset_id: str, results: list[tuple[str, int, str | None]]) -> None:
    """One row per ``(suite_name, passed, score_json)``."""
    conn = get_connection(tmp_db)
    try:
        for i, (suite, passed, score_json) in enumerate(results):
            conn.execute(
                "INSERT INTO eval_results (id, asset_id, suite_name, passed, score_json, run_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (f"r{i}", asset_id, suite, passed, score_json, f"2026-06-11T00:00:{i:02d}+00:00"),
            )
        conn.commit()
    finally:
        conn.close()


def _score(tmp_db: Path, asset_id: str) -> float | None:
    conn = get_connection(tmp_db)
    try:
        return _latest_eval_score(conn, asset_id)
    finally:
        conn.close()


_NOT_A_NUMBER = [
    '"0.5"',
    '"0.95"',
    '""',
    "true",
    "false",
    "[0.95]",
    '{"value": 0.95}',
    "NaN",
    "Infinity",
    "-Infinity",
    "1e400",
    "1" + "0" * 400,  # an integer no float can hold
]


@pytest.mark.parametrize("value", _NOT_A_NUMBER, ids=lambda v: v[:20])
def test_a_score_that_is_not_a_finite_number_counts_as_zero(
    tmp_db: Path, fixtures_dir: Path, value: str
) -> None:
    asset_id = _register_agent(tmp_db, fixtures_dir)
    _seed(tmp_db, asset_id, [("safety", 1, '{"score": ' + value + "}")])
    assert _score(tmp_db, asset_id) == 0.0


@pytest.mark.parametrize(
    "stored",
    ['"0.5"', "true", "NaN", "[0.95]", "not json", "[" * 100_000],
    ids=["string", "bool", "nan", "list", "unreadable", "too-deep"],
)
def test_a_bare_or_unreadable_stored_score_counts_as_zero(
    tmp_db: Path, fixtures_dir: Path, stored: str
) -> None:
    asset_id = _register_agent(tmp_db, fixtures_dir)
    _seed(tmp_db, asset_id, [("safety", 1, stored)])
    assert _score(tmp_db, asset_id) == 0.0


@pytest.mark.parametrize("order", [("safety", "smoke"), ("smoke", "safety")])
def test_a_nan_score_is_not_hidden_by_another_suite(
    tmp_db: Path, fixtures_dir: Path, order: tuple[str, str]
) -> None:
    asset_id = _register_agent(tmp_db, fixtures_dir)
    scores = {"safety": '{"score": NaN}', "smoke": '{"score": 0.95}'}
    _seed(tmp_db, asset_id, [(suite, 1, scores[suite]) for suite in order])
    assert _score(tmp_db, asset_id) == 0.0


@pytest.mark.parametrize(
    ("passed", "stored", "expected"),
    [
        (1, None, 1.0),
        (0, None, 0.0),
        (1, "{}", 1.0),
        (1, "null", 1.0),
        (1, '{"score": null}', 1.0),
        (0, '{"score": null}', 0.0),
        (1, '{"score": 0.5}', 0.5),
        (1, "0.5", 0.5),
        (1, '{"score": 1}', 1.0),
    ],
)
def test_no_score_and_a_numeric_score_keep_their_meaning(
    tmp_db: Path, fixtures_dir: Path, passed: int, stored: str | None, expected: float
) -> None:
    asset_id = _register_agent(tmp_db, fixtures_dir)
    _seed(tmp_db, asset_id, [("safety", passed, stored)])
    assert _score(tmp_db, asset_id) == expected


def test_the_promote_policy_is_given_zero_for_a_string_score(
    tmp_db: Path, fixtures_dir: Path
) -> None:
    asset_id = _register_agent(tmp_db, fixtures_dir)
    _seed(tmp_db, asset_id, [("safety", 1, '{"score": "0.5"}')])
    engine = _allow_engine()
    with patch("novafabric.registry.service.get_policy_engine", return_value=engine):
        promote_asset(
            "kube-rca-agent", "v1.0.0", AssetStatus.staging, actor="tester", db_path=tmp_db
        )
    assert engine.evaluate.call_args[0][0].resource.eval_score == 0.0
