"""A JSON integer too large for a float is bad input (exit 2), not a traceback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.drift import app

runner = CliRunner()

HUGE = 10**400
SAMPLES = {"baseline": [1.0, 2.0], "window": [1.0, 2.0]}
CALL = {"name": "t", "arguments": {}}


@pytest.mark.parametrize(
    ("command", "document"),
    [
        ("detect", {"metric": "m", **SAMPLES, "threshold": HUGE}),
        ("detect", {"metric": "m", "baseline": [HUGE], "window": [1.0], "threshold": 0.2}),
        (
            "detect",
            {"kind": "behavioral", "dimension": "d", **SAMPLES, "threshold": HUGE},
        ),
        ("silent-failure", {"runs": [], "threshold": HUGE}),
        (
            "silent-failure",
            {
                "runs": [{"run_id": "r", "status": "success", "quality_signal": HUGE}],
                "threshold": 1,
            },
        ),
        ("fingerprint", {"run": {"calls": [CALL], "scores": [HUGE]}}),
        (
            "fingerprint",
            {"run": {"calls": [CALL]}, "baseline": {"calls": [CALL]}, "threshold": HUGE},
        ),
    ],
    ids=[
        "detect-threshold",
        "detect-sample",
        "behavioral-threshold",
        "silent-threshold",
        "silent-quality",
        "fingerprint-score",
        "fingerprint-threshold",
    ],
)
def test_huge_number_exits_2(tmp_path: Path, command: str, document: dict[str, Any]) -> None:
    path = tmp_path / "doc.json"
    path.write_text(json.dumps(document))

    result = runner.invoke(app, [command, str(path)])

    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == 2, result.output
