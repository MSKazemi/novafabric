"""``StatisticalContext.sample_size`` honours the schema's ``minimum: 1``.

The regression z-test divides by the sample size. A result with
``sample_size: 0`` (or a negative one) used to load, and
``nova eval compare --min-samples 0`` then crashed with ZeroDivisionError (or a
math domain error) instead of reporting the file as invalid.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evals.result import StatisticalContext

runner = CliRunner()


def test_sample_size_one_is_accepted() -> None:
    assert StatisticalContext(sample_size=1).sample_size == 1


def test_sample_size_absent_is_accepted() -> None:
    assert StatisticalContext().sample_size is None


@pytest.mark.parametrize("size", [0, -1, -100])
def test_sample_size_below_one_is_refused(size: int) -> None:
    with pytest.raises(ValidationError, match="sample_size"):
        StatisticalContext(sample_size=size)


def _result_file(path: Path, *, sample_size: int, value: float) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "suite_id": "s",
                "suite_version": "1",
                "oci_digest": "",
                "run_at": "2026-12-11T00:00:00Z",
                "capsule_id": "c",
                "passed": True,
                "metrics": [
                    {
                        "name": "accuracy",
                        "value": value,
                        "unit": "ratio",
                        "threshold": 0.0,
                        "passed": True,
                    }
                ],
                "statistical_context": {
                    "sample_size": sample_size,
                    "confidence_interval": [value - 0.1, value + 0.1],
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def test_compare_with_a_zero_sample_size_is_a_named_error_not_a_crash(tmp_path: Path) -> None:
    baseline = _result_file(tmp_path / "b.json", sample_size=0, value=0.9)
    candidate = _result_file(tmp_path / "c.json", sample_size=0, value=0.5)
    res = runner.invoke(
        app, ["eval", "compare", str(baseline), str(candidate), "--min-samples", "0"]
    )
    assert isinstance(res.exception, SystemExit), res.output
    assert res.exit_code == 1, res.output
    assert "Error parsing baseline JSON" in res.output
    assert "sample_size" in res.output
