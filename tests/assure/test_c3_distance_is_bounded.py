"""A C3 distance must be a finite number in [0, 1] when a record is built (ADR-0147).

``record_canary_run(drift_score=...)`` and ``RunOutcome.distance`` accepted NaN, infinity
and values outside [0, 1]. A NaN compares false with every number, so it scrambled the
``worst_regressions`` order silently, and ``json.dumps`` wrote it as ``NaN``, which is not
JSON. The check sits at construction only: a stored facet that already holds such a value
stays readable (owner decision A26).
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.assure.canary import (
    CanaryError,
    attach_facet,
    facet_from_capsule,
    record_canary_run,
)
from novafabric.assure.impact import ImpactReport, RunOutcome, build_report
from novafabric.cli.assure_canary import app as canary_app
from novafabric.cli.assure_impact import app as impact_app

STACK = {"model:gpt": "2026-07-18", "tool:search": "1.2.0"}
RAN_AT = "2026-07-12T00:00:00Z"

BAD_SCORES = [math.nan, math.inf, -math.inf, -0.01, 1.01, 10**400, "abc", [0.5], True]
BAD_IDS = ["nan", "inf", "-inf", "below-0", "above-1", "huge-int", "text", "list", "bool"]


# ── canary: construction ──────────────────────────────────────────────────


@pytest.mark.parametrize("score", BAD_SCORES, ids=BAD_IDS)
def test_canary_refuses_a_drift_score_that_is_not_a_distance(score: object) -> None:
    with pytest.raises(CanaryError, match="drift_score"):
        record_canary_run(
            "bl-1", ran_at=RAN_AT, stack=STACK, equivalent=False,
            drift_score=score,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("score", [0.0, 0.5, 1.0, 0, 1, "0.25"])
def test_canary_accepts_the_closed_unit_interval(score: object) -> None:
    run = record_canary_run(
        "bl-1", ran_at=RAN_AT, stack=STACK, equivalent=True,
        drift_score=score,  # type: ignore[arg-type]
    )
    assert run.drift_score == float(score)  # type: ignore[arg-type]


def test_canary_without_a_drift_score_still_records() -> None:
    run = record_canary_run("bl-1", ran_at=RAN_AT, stack=STACK, equivalent=True)
    assert run.drift_score is None


def test_a_stored_canary_facet_with_a_nan_score_stays_readable() -> None:
    # A26: a facet written before the check must not become unreadable.
    capsule = attach_facet(
        {}, record_canary_run("bl-1", ran_at=RAN_AT, stack=STACK, equivalent=True)
    )
    capsule["facets"]["canary_run"]["drift_score"] = math.nan

    run = facet_from_capsule(capsule)

    assert run is not None
    assert run.drift_score is not None
    assert math.isnan(run.drift_score)


# ── impact: construction ──────────────────────────────────────────────────


@pytest.mark.parametrize("distance", [math.nan, math.inf, -0.1, 1.5])
def test_run_outcome_refuses_a_distance_outside_the_unit_interval(distance: float) -> None:
    with pytest.raises(ValueError):
        RunOutcome(baseline_id="bl-1", equivalent=False, distance=distance)


@pytest.mark.parametrize("field", ["tokens_before", "tokens_after"])
def test_run_outcome_refuses_negative_tokens(field: str) -> None:
    with pytest.raises(ValueError):
        RunOutcome.model_validate({"baseline_id": "bl-1", "equivalent": True, field: -1})


def test_worst_regressions_order_by_distance_at_the_bounds() -> None:
    report = build_report(
        [
            RunOutcome(baseline_id="a", equivalent=False, distance=0.0),
            RunOutcome(baseline_id="b", equivalent=False, distance=1.0),
            RunOutcome(baseline_id="c", equivalent=False),
        ],
        from_model="m1",
        to_model="m2",
    )
    assert [r.baseline_id for r in report.worst_regressions] == ["b", "a", "c"]


def test_a_stored_impact_report_with_a_nan_distance_stays_readable() -> None:
    block = build_report(
        [RunOutcome(baseline_id="a", equivalent=False, distance=0.5)],
        from_model="m1",
        to_model="m2",
    ).model_dump()
    block["worst_regressions"][0]["distance"] = math.nan

    report = ImpactReport.model_validate(block)

    distance = report.worst_regressions[0].distance
    assert distance is not None
    assert math.isnan(distance)


# ── CLI: bad input exits 2, never a traceback or NaN on stdout ────────────


def test_canary_cli_refuses_nan_drift_score(tmp_path: Path) -> None:
    doc = tmp_path / "run.json"
    # json.dumps writes NaN; json.loads reads it back — the input the CLI receives.
    doc.write_text(
        json.dumps(
            {"baseline_id": "bl-1", "ran_at": RAN_AT, "stack": STACK,
             "equivalent": True, "drift_score": math.nan}
        ),
        encoding="utf-8",
    )

    result = CliRunner().invoke(canary_app, ["record", "--run", str(doc)])

    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 2
    assert "NaN" not in result.stdout


def test_impact_cli_refuses_nan_distance(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus.json"
    corpus.write_text(
        json.dumps(
            {"from_model": "m1", "to_model": "m2",
             "runs": [{"baseline_id": "a", "equivalent": False, "distance": math.nan}]}
        ),
        encoding="utf-8",
    )

    result = CliRunner().invoke(impact_app, ["report", "--corpus", str(corpus)])

    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 2
    assert "NaN" not in result.stdout
