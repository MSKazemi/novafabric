"""A check that had nothing to look at says so."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app


@pytest.mark.parametrize("empty", ["", "  ", "{dir}"])
def test_a_bundle_with_no_policy_is_not_tested_as_passed(tmp_path: Path, empty: str) -> None:
    (tmp_path / "notes.txt").write_text("not a policy")
    bundle = empty.format(dir=tmp_path)

    with patch("novafabric.policy._opa_sandbox.run_opa") as run_opa:
        result = CliRunner().invoke(app, ["policy", "test", "--bundle", bundle])

    assert result.exit_code == 2, result.output
    run_opa.assert_not_called()


@pytest.mark.parametrize("mode", ["set", "ordered", "edit"])
def test_two_empty_trajectories_are_noted(tmp_path: Path, mode: str) -> None:
    empty = tmp_path / "empty.json"
    empty.write_text("[]")

    result = CliRunner().invoke(
        app,
        ["replay-equivalence", "check", "--baseline", str(empty), "--replay", str(empty),
         "--mode", mode],
    )

    assert result.exit_code == 0, result.output
    assert "no call was compared" in result.output
