"""``nova eval compare`` refuses unusable options and prints names as written."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evals.result import EvalResult, Metric

runner = CliRunner()

TAG = "x[/b]"


def _result(path: Path, value: float = 0.9, name: str = "acc", suite: str = "s") -> str:
    path.write_text(
        EvalResult(
            suite_id=suite,
            suite_version="1",
            oci_digest="",
            run_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            capsule_id="c",
            passed=True,
            metrics=[Metric(name=name, value=value, unit="u", threshold=0.5, passed=True)],
        ).model_dump_json()
    )
    return str(path)


def _compare(*args: str, exit_code: int) -> Any:
    result = runner.invoke(app, ["eval", "compare", *args], env={"COLUMNS": "400"})
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == exit_code, result.output
    return result


@pytest.mark.parametrize(
    "options",
    [
        ["--alpha", "nan"],
        ["--alpha", "inf"],
        ["--alpha", "0"],
        ["--alpha", "1"],
        ["--alpha", "-0.1"],
        ["--min-samples", "0"],
    ],
    ids=["nan", "inf", "zero", "one", "negative", "min-samples"],
)
def test_unusable_option_exits_2_without_a_verdict(tmp_path: Path, options: list[str]) -> None:
    baseline = _result(tmp_path / "b.json", 0.9)
    candidate = _result(tmp_path / "c.json", 0.1)
    result = _compare(baseline, candidate, *options, exit_code=2)
    assert "NO REGRESSION" not in result.output


def test_suite_ids_and_metric_names_are_printed_as_written(tmp_path: Path) -> None:
    baseline = _result(tmp_path / "b.json", name=TAG, suite=TAG)
    candidate = _result(tmp_path / "c.json", name=TAG, suite=TAG)
    result = _compare(baseline, candidate, exit_code=0)
    assert result.output.count(TAG) >= 2


def test_mismatched_suites_and_missing_metrics_are_printed_as_written(tmp_path: Path) -> None:
    baseline = _result(tmp_path / "b.json", name=TAG, suite="a" + TAG)
    candidate = _result(tmp_path / "c.json", name="other", suite="b" + TAG)
    result = _compare(baseline, candidate, exit_code=2)
    assert "a" + TAG in result.output
    assert "b" + TAG in result.output


def test_paths_and_parse_errors_are_printed_as_written(tmp_path: Path) -> None:
    good = _result(tmp_path / "g.json")
    missing = _compare(str(tmp_path / TAG), good, exit_code=1)
    assert TAG in missing.output.replace("\n", "")
    bad = tmp_path / "bad.json"
    bad.write_text(f'{{"suite_id": "{TAG}"}}')
    parsed = _compare(good, str(bad), exit_code=1)
    assert "Error parsing candidate JSON" in parsed.output
