"""``nova eval run`` reads a PASS its own metrics contradict as a FAIL.

The overall ``passed`` and every metric are written by the suite adapter (a
container suite prints them from inside its image). The EvalResult schema says
``passed`` is true only when every metric passes, so a result claiming PASS
while a metric failed, or carrying a NaN score, must not exit 0. Adapter and
capsule values are also rendered as text, never as Rich markup.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

import novafabric.cli.eval_run as eval_run_mod
from novafabric.cli.main import app
from novafabric.evals import EvalResult, Metric

runner = CliRunner()


def _metric(
    name: str, *, value: float = 1.0, passed: bool = True, threshold: float = 0.5
) -> Metric:
    return Metric(name=name, value=value, unit="score", threshold=threshold, passed=passed)


def _result(
    *, passed: bool, metrics: list[Metric], capsule_id: str = "01TESTCAPSULE"
) -> EvalResult:
    return EvalResult(
        suite_id="fake-suite-v1",
        suite_version="0.1.0",
        oci_digest="",
        run_at=datetime(2026, 12, 11, tzinfo=timezone.utc),
        capsule_id=capsule_id,
        passed=passed,
        metrics=metrics,
    )


class _FakeAdapter:
    def __init__(self, result: EvalResult) -> None:
        self._result = result

    def suite_id(self) -> str:
        return "fake-suite-v1"

    def version(self) -> str:
        return "0.1.0"

    def oci_digest(self) -> str:
        return ""

    def run(self, capsule_path: Path, config: dict[str, str]) -> EvalResult:  # noqa: ARG002
        return self._result


def _invoke(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, result: EvalResult, *extra: str):
    monkeypatch.setattr(eval_run_mod, "load_eval_suite", lambda _suite: _FakeAdapter(result))
    return runner.invoke(
        app, ["eval", "run", str(tmp_path), "--suite", "fake-suite-v1", *extra]
    )


def test_consistent_pass_exits_0(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    res = _invoke(
        monkeypatch, tmp_path, _result(passed=True, metrics=[_metric("a"), _metric("b")])
    )
    assert res.exit_code == 0, res.output
    assert "PASS" in res.output
    assert "Treating the run as FAIL" not in res.output


def test_pass_with_a_failed_metric_exits_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _result(
        passed=True,
        metrics=[_metric("accuracy"), _metric("task_completion", value=0.1, passed=False)],
    )
    res = _invoke(monkeypatch, tmp_path, result)
    assert res.exit_code == 1, res.output
    assert "task_completion" in res.output
    assert "Treating the run as FAIL" in res.output
    assert "✓ PASS" not in res.output


def test_pass_with_a_nan_score_exits_1(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    result = _result(passed=True, metrics=[_metric("accuracy", value=math.nan, passed=True)])
    res = _invoke(monkeypatch, tmp_path, result)
    assert res.exit_code == 1, res.output
    assert "accuracy" in res.output
    assert "Treating the run as FAIL" in res.output


def test_honest_fail_exits_1_without_the_contradiction_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _result(passed=False, metrics=[_metric("accuracy", value=0.1, passed=False)])
    res = _invoke(monkeypatch, tmp_path, result)
    assert res.exit_code == 1, res.output
    assert "FAIL" in res.output
    assert "Treating the run as FAIL" not in res.output


def test_output_file_keeps_the_suites_own_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "result.json"
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    result = _result(
        passed=True, metrics=[_metric("task_completion", value=0.1, passed=False)]
    )
    monkeypatch.setattr(eval_run_mod, "load_eval_suite", lambda _suite: _FakeAdapter(result))
    res = runner.invoke(
        app,
        ["eval", "run", str(capsule), "--suite", "fake-suite-v1", "--output", str(out)],
    )
    assert res.exit_code == 1, res.output
    data = json.loads(out.read_text())
    assert data["passed"] is True
    assert data["metrics"][0]["passed"] is False


@pytest.mark.parametrize("target", ["missing-dir/result.json", "a-directory"])
def test_an_unwritable_output_exits_1_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, target: str
) -> None:
    """``output.write_text`` raised OSError straight out of the command."""
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (tmp_path / "a-directory").mkdir()
    out = tmp_path / target
    result = _result(passed=True, metrics=[_metric("a")])
    monkeypatch.setattr(eval_run_mod, "load_eval_suite", lambda _suite: _FakeAdapter(result))
    res = runner.invoke(
        app,
        ["eval", "run", str(capsule), "--suite", "fake-suite-v1", "--output", str(out)],
    )
    assert isinstance(res.exception, SystemExit), res.exception
    assert res.exit_code == 1, res.output
    assert "could not write the result" in res.output
    assert "Result written to" not in res.output


def test_an_unwritable_output_path_with_markup_is_shown_as_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    out = tmp_path / "[bold]nope" / "result.json"
    result = _result(passed=True, metrics=[_metric("a")])
    monkeypatch.setattr(eval_run_mod, "load_eval_suite", lambda _suite: _FakeAdapter(result))
    res = runner.invoke(
        app,
        ["eval", "run", str(capsule), "--suite", "fake-suite-v1", "--output", str(out)],
    )
    assert isinstance(res.exception, SystemExit), res.exception
    assert res.exit_code == 1
    assert "[bold]nope" in res.output


def test_a_writable_output_still_exits_0(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    out = tmp_path / "result.json"
    result = _result(passed=True, metrics=[_metric("a")])
    monkeypatch.setattr(eval_run_mod, "load_eval_suite", lambda _suite: _FakeAdapter(result))
    res = runner.invoke(
        app,
        ["eval", "run", str(capsule), "--suite", "fake-suite-v1", "--output", str(out)],
    )
    assert res.exit_code == 0, res.output
    assert json.loads(out.read_text())["suite_id"] == "fake-suite-v1"


def test_passed_flag_with_value_below_threshold_is_inconsistent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _result(passed=True, metrics=[_metric("accuracy", value=0.2, passed=True)])
    res = _invoke(monkeypatch, tmp_path, result)
    assert res.exit_code == 1, res.output
    assert "Inconsistent metric: accuracy" in res.output
    assert "✓ PASS" not in res.output


def test_failed_flag_with_value_above_threshold_is_inconsistent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _result(
        passed=True, metrics=[_metric("a"), _metric("recall", value=0.9, passed=False)]
    )
    res = _invoke(monkeypatch, tmp_path, result)
    assert res.exit_code == 1, res.output
    assert "Inconsistent metric: recall" in res.output
    assert "✓ PASS" not in res.output


def test_consistent_metrics_print_no_inconsistency_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _result(passed=True, metrics=[_metric("a", value=0.5, passed=True)])
    res = _invoke(monkeypatch, tmp_path, result)
    assert res.exit_code == 0, res.output
    assert "Inconsistent metric" not in res.output


@pytest.mark.parametrize("threshold", [math.nan, math.inf, -math.inf])
def test_non_finite_threshold_is_unverifiable_and_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, threshold: float
) -> None:
    # threshold is required by the schema: a non-finite one is a malformed metric
    # whose passed flag cannot be checked, never a flag-only pass.
    result = _result(
        passed=True, metrics=[_metric("a", value=0.1, passed=True, threshold=threshold)]
    )
    res = _invoke(monkeypatch, tmp_path, result)
    assert res.exit_code == 1, res.output
    assert "Unverifiable metric: a" in res.output
    assert "threshold is not a finite number" in res.output
    assert "✓ PASS" not in res.output


def test_unverifiable_metric_name_is_escaped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _result(
        passed=True, metrics=[_metric("[/]", value=1.0, passed=True, threshold=math.nan)]
    )
    res = _invoke(monkeypatch, tmp_path, result)
    assert isinstance(res.exception, SystemExit), res.output
    assert res.exit_code == 1, res.output
    assert "Unverifiable metric: [/]" in res.output


def test_inconsistent_metric_name_is_escaped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _result(passed=True, metrics=[_metric("[/]", value=0.1, passed=True)])
    res = _invoke(monkeypatch, tmp_path, result)
    assert isinstance(res.exception, SystemExit), res.output
    assert res.exit_code == 1, res.output
    assert "Inconsistent metric: [/]" in res.output


def test_markup_in_capsule_and_metric_values_is_shown_as_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _result(
        passed=True,
        metrics=[_metric("[bold]m[/bold]")],
        capsule_id="[/]",
    )
    res = _invoke(monkeypatch, tmp_path, result)
    assert res.exception is None or isinstance(res.exception, SystemExit), res.output
    assert res.exit_code == 0, res.output
    assert "[/]" in res.output
    assert "[bold]m[/bold]" in res.output
