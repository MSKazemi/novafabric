"""ADR-0146 D5 — fairness totals that are not resource totals are refused, not reported.

A negative total used to make another agent's share exceed 100% (exit 0); NaN or infinity
(``1e999`` is valid JSON and loads as ``inf``) turned every figure into NaN; a dimension that
was not an ``{agent: total}`` map crashed the CLI with a traceback instead of exit 2.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.cost.fairness import build_fairness_report, compute_fairness

runner = CliRunner()


@pytest.mark.parametrize("bad", [-5.0, -1, math.nan, math.inf, -math.inf])
def test_negative_or_non_finite_total_is_refused(bad: float) -> None:
    with pytest.raises(ValueError, match="agent 'b'"):
        compute_fairness({"a": 10.0, "b": bad}, dimension="cost")


@pytest.mark.parametrize("bad", ["5", None, True, [1.0]])
def test_non_numeric_total_is_refused(bad: object) -> None:
    with pytest.raises(TypeError, match="must be a number"):
        compute_fairness({"a": 1.0, "b": bad}, dimension="cost")  # type: ignore[dict-item]


def test_non_mapping_dimension_is_a_type_error() -> None:
    with pytest.raises(TypeError, match="must map agent to total"):
        build_fairness_report({"cost": [1.0, 2.0]})  # type: ignore[dict-item]


def test_zero_and_integer_totals_still_accepted() -> None:
    metric = compute_fairness({"a": 3, "b": 0}, dimension="calls")
    assert metric.shares == {"a": 1.0, "b": 0.0}
    assert math.isclose(metric.gini, 0.5, abs_tol=1e-9)


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "totals.json"
    path.write_text(text)
    return path


@pytest.mark.parametrize(
    "text",
    [
        json.dumps({"totals": {"cost": {"a": 10.0, "b": -5.0}}}),
        '{"totals": {"cost": {"a": 10.0, "b": 1e999}}}',  # valid JSON, loads as inf
        json.dumps({"totals": {"cost": [1.0, 2.0]}}),
    ],
)
def test_cli_exits_two_on_bad_totals(tmp_path: Path, text: str) -> None:
    result = runner.invoke(app, ["cost", "fairness", str(_write(tmp_path, text)), "--json"])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)  # a clean exit, not a traceback
