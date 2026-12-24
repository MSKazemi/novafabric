"""A missing or unusable input is refused, not answered with an empty result.

An input that is there and empty stays a success.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_EVENTS = ["server", "list-scim-events"]
_KEYS = ["server", "api-key", "list"]
_EXPORT = ["server", "usage", "export"]
_RECONCILE = ["server", "usage", "reconcile"]
_INDEPENDENCE = ["export-model-independence", "--model", "m"]
_DRIFT = [
    "drift", "collect", "--emit", "root-cause", "--run", "a", "--baseline-run", "b",
]


@pytest.mark.parametrize(
    "command",
    [
        [*_EVENTS, "--db-path"],
        [*_KEYS, "--db-path"],
        [*_EXPORT, "--db-path"],
        [*_RECONCILE, "--db-path"],
        [*_INDEPENDENCE, "--data-dir"],
        [*_INDEPENDENCE, "--policy-db"],
        [*_DRIFT, "--lineage-db"],
        ["suggest-register", "--runs-dir"],
        ["insights", "--cost-db"],
        ["policy", "list", "--bundle"],
        ["experiment", "list", "--experiments-dir"],
        ["view", "list", "--views-dir"],
    ],
    ids=lambda command: " ".join(command[:3] + command[-1:]),
)
def test_a_named_missing_input_exits_2_and_creates_nothing(
    tmp_path: Path, command: list[str]
) -> None:
    missing = tmp_path / "missing"

    result = runner.invoke(app, [*command, str(missing)])

    assert result.exit_code == 2, result.output
    assert "missing" in result.output
    assert not missing.exists()


@pytest.mark.parametrize(
    "command",
    [
        ["serve", "--experimental", "--no-browser", "--db-path"],
        [*_INDEPENDENCE, "--policy-db"],
        [*_DRIFT, "--lineage-db"],
        ["insights", "--cost-db"],
    ],
    ids=lambda command: " ".join(command[:2]),
)
def test_a_garbage_database_exits_2(tmp_path: Path, command: list[str]) -> None:
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"not a database" * 100)

    result = runner.invoke(app, [*command, str(garbage)])

    assert result.exit_code == 2, result.output
    assert "garbage.db" in result.output.replace("\n", "")


@pytest.mark.parametrize(
    "command",
    [
        ["policy", "list", "--bundle"],
        ["experiment", "list", "--experiments-dir"],
        ["view", "list", "--views-dir"],
        ["suggest-register", "--runs-dir"],
    ],
    ids=lambda command: command[0],
)
def test_an_empty_directory_is_a_success(tmp_path: Path, command: list[str]) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()

    result = runner.invoke(app, [*command, str(empty)])

    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("command", [_EVENTS, _KEYS, _EXPORT], ids=" ".join)
def test_an_empty_database_is_a_success(tmp_path: Path, command: list[str]) -> None:
    empty = tmp_path / "empty.db"
    empty.touch()

    result = runner.invoke(app, [*command, "--db-path", str(empty)])

    assert result.exit_code == 0, result.output


def test_an_empty_policy_bundle_value_is_refused() -> None:
    result = runner.invoke(app, ["policy", "list", "--bundle", ""])

    assert result.exit_code == 2, result.output


@pytest.mark.parametrize("fmt", [[], ["--json"]], ids=["text", "json"])
def test_the_evidence_gate_exits_2_when_it_has_nothing_to_judge(
    tmp_path: Path, fmt: list[str]
) -> None:
    # The verdict cases that exit 0 are in tests/eval/test_evidence_gate.py.
    args = ["eval", "evidence-gate", "nope-a", "nope-b", "--metric", "exact_match"]
    args += ["--direction", "higher-better", "--experiments-dir", str(tmp_path), *fmt]

    result = runner.invoke(app, args)

    assert result.exit_code == 2, result.output
    assert "UNKNOWN" in result.output
    assert "could not evaluate" in result.output


def test_kg_audit_of_an_empty_file_exits_1(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    # A healthy store exits 0 in tests/kg/test_kg_cli.py.
    store = tmp_path / "kg.kuzu"
    store.touch()

    result = runner.invoke(app, ["kg", "audit", "--path", str(store)])

    assert result.exit_code == 1, result.output
    assert "No issues detected" not in result.output
