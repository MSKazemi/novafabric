"""``nova trend`` maps an empty or inverted --since/--until window to exit 2."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

SINCE = "2026-07-09T00:00:00Z"
UNTIL = "2026-07-13T00:00:00Z"


@pytest.mark.parametrize(
    ("since", "until"),
    [(UNTIL, SINCE), (SINCE, SINCE)],
    ids=["inverted", "equal"],
)
def test_empty_or_inverted_window_exits_2(
    capsule_dir: Path, since: str, until: str
) -> None:
    result = runner.invoke(
        app,
        ["trend", "--metric", "cost", "--since", since, "--until", until,
         "--capsule-dir", str(capsule_dir)],
    )
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "--since must be before --until" in result.output
    assert "no capsules matched" not in result.output


def test_ordered_window_exits_0(capsule_dir: Path) -> None:
    result = runner.invoke(
        app,
        ["trend", "--metric", "cost", "--since", SINCE, "--until", UNTIL,
         "--capsule-dir", str(capsule_dir)],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["window"] == {"since": SINCE, "until": UNTIL}
