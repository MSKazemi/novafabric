"""A mistyped output format is refused; it was read as the default, with exit 0."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.mark.parametrize(
    "args",
    [
        ["audit", "report", "--format", "yaml"],
        ["ledger", "status", "no-capsule", "--format", "yaml"],
        ["mcp", "risk-report", "no-manifest.json", "--format", "yaml"],
        ["energy", "report", "no-capsule", "--format", "yaml"],
        ["prompt", "diff", "a@1", "a@2", "--output-format", "yaml"],
        ["kg", "query", "agent", "--output", "yaml"],
        ["kg", "audit", "--output", "yaml"],
        ["kg", "entity-queue", "list", "--output", "yaml"],
        ["kg", "entity-queue", "stats", "--output", "yaml"],
    ],
    ids=lambda args: " ".join(args[:3]),
)
def test_an_unknown_format_exits_two_and_names_the_choices(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, args)

    assert result.exit_code == 2, result.output
    assert "must be one of" in result.stderr
    assert "got 'yaml'" in result.stderr
