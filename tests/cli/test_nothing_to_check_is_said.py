"""A check that had nothing to look at says so."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.policy._bundle_tests import nothing_to_test


@pytest.mark.parametrize("empty", ["", "  ", "{dir}"])
def test_a_bundle_with_no_policy_is_not_tested_as_passed(tmp_path: Path, empty: str) -> None:
    (tmp_path / "notes.txt").write_text("not a policy")
    bundle = empty.format(dir=tmp_path)

    with patch("novafabric.policy._opa_sandbox.run_opa") as run_opa:
        result = CliRunner().invoke(app, ["policy", "test", "--bundle", bundle])

    assert result.exit_code == 2, result.output
    run_opa.assert_not_called()


def test_a_bundle_with_rules_and_no_test_is_not_passed(tmp_path: Path) -> None:
    (tmp_path / "gate.rego").write_text(
        "package gate\n\n# test_not_a_rule\ndefault allow := false\n\nallow if input.test_ok\n"
    )

    with patch("novafabric.policy._opa_sandbox.run_opa") as run_opa:
        result = CliRunner().invoke(app, ["policy", "test", "--bundle", str(tmp_path)])

    assert result.exit_code == 2, result.output
    assert "no test_ rule" in " ".join(result.output.split())
    run_opa.assert_not_called()


@pytest.mark.parametrize(
    "rule",
    ["test_a if true", "test_a { true }", "todo_test_a := true", "gate.test_a if true",
     "default test_a := true", "allow := true; test_a := true"],
)
def test_a_test_rule_is_seen_however_it_is_written(tmp_path: Path, rule: str) -> None:
    (tmp_path / "gate_test.rego").write_text(f"package gate\n\n{rule}\n")

    assert nothing_to_test(str(tmp_path)) is None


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
