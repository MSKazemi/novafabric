# Copyright 2024 NovaFabric Contributors
# SPDX-License-Identifier: Apache-2.0
"""``nova replay-equivalence check --tolerance`` must be a finite number.

``--tolerance nan`` passed the ``tolerance < 0`` guard (every comparison with NaN
is false), reported "distance 0.0 exceeds tolerance nan" for identical
trajectories, and wrote ``NaN`` into the JSON verdict, which is not JSON.
``inf`` admitted every divergence and was written as ``Infinity``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

BASE = [{"name": "search", "arguments": {"q": "a"}}]


def _write(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(BASE))
    return path


def _check(tmp_path: Path, tolerance: str):
    return CliRunner().invoke(app, [
        "replay-equivalence", "check",
        "--baseline", str(_write(tmp_path, "b.json")),
        "--replay", str(_write(tmp_path, "r.json")),
        "--tolerance", tolerance,
    ])


@pytest.mark.parametrize("value", ["nan", "NaN", "inf", "Infinity"])
def test_non_finite_tolerance_exits_two(tmp_path: Path, value: str) -> None:
    result = _check(tmp_path, value)
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2, result.output
    assert "finite" in result.output
    assert "NaN" not in result.stdout and "Infinity" not in result.stdout


@pytest.mark.parametrize("value", ["0", "0.25", "1.0"])
def test_finite_tolerance_still_works(tmp_path: Path, value: str) -> None:
    result = _check(tmp_path, value)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["tolerance"] == float(value)


def test_negative_tolerance_still_exits_two(tmp_path: Path) -> None:
    result = _check(tmp_path, "-0.5")
    assert result.exit_code == 2, result.output
    assert "negative" in result.output
