"""ADR-0146 D3 — a non-finite or non-object run is refused, not attributed.

NaN passed the negative-cost check, so the total was NaN and ``wasted_fraction`` came out
0.0 (``nan > 0`` is false): "0% wasted" on an unknown total. Infinity (``1e999`` is valid
JSON) gave ``wasted = inf - inf = NaN``. A run that was not an object crashed the CLI with
``AttributeError`` instead of exit 2.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.cost.spend_attribution import attribute_spend

runner = CliRunner()


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_cost_is_refused(bad: float) -> None:
    runs = [
        {"run_id": "r1", "status": "success", "cost": 1.0},
        {"run_id": "r2", "status": "failed", "cost": bad},
    ]
    with pytest.raises(ValueError, match="'r2' has a non-finite cost"):
        attribute_spend(runs)


@pytest.mark.parametrize("bad", [1, "r1", None, ["r1", "success", 1.0]])
def test_non_object_run_is_a_type_error(bad: object) -> None:
    with pytest.raises(TypeError, match="each run must be an object"):
        attribute_spend([bad])  # type: ignore[list-item]


def test_large_finite_cost_still_attributed() -> None:
    report = attribute_spend(
        [
            {"run_id": "r1", "status": "success", "cost": 1e300},
            {"run_id": "r2", "status": "failed", "cost": 0},
        ]
    )
    assert report.total_spend == 1e300
    assert report.wasted_spend == 0.0
    assert report.wasted_fraction == 0.0


@pytest.mark.parametrize(
    "text",
    [
        '{"runs": [{"run_id": "r1", "status": "failed", "cost": 1e999}]}',  # loads as inf
        '{"runs": [{"run_id": "r1", "status": "failed", "cost": NaN}]}',
        json.dumps({"runs": [1, 2]}),
    ],
)
def test_cli_exits_two_on_bad_runs(tmp_path: Path, text: str) -> None:
    path = tmp_path / "runs.json"
    path.write_text(text)
    result = runner.invoke(app, ["cost", "attribute", str(path), "--json"])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)  # a clean exit, not a traceback
