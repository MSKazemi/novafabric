"""Asset and prompt diffs report every spec change; listings say what they resolved.

The field diffs compared with ``!=`` (``true`` to ``1`` was "identical") and
flattened an empty object to nothing (adding ``{}`` was "identical").
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import novafabric.cli.asset as asset_cli
import novafabric.cli.diff as diff_cli
import novafabric.cli.eval_run as eval_cli
from novafabric.capture.orchestrator import check_asset_status
from novafabric.cli.main import app
from novafabric.registry.labels import list_labels, set_label
from novafabric.registry.prompts import register_prompt_version
from novafabric.registry.service import register_asset, unregister_asset
from novafabric.registry.spec_diff import spec_field_diff
from novafabric.spec.models import ModelSpec

runner = CliRunner()


@pytest.fixture()
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    return tmp_path / "registry.db"


def _register_model(db_path: Path, version: str, artifact_path: str = "model.pt") -> None:
    spec = ModelSpec(
        novafabric_spec_version="0.1.0",
        name="scorer",
        version=version,
        spec={"framework": "pytorch", "artifact_path": artifact_path},
    )
    register_asset(spec, db_path.parent / f"scorer-{version}.yaml", db_path=db_path)


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ({"k": True}, {"k": 1}, ({}, {}, {"k": {"from": True, "to": 1}})),
        ({"k": [False]}, {"k": [0]}, ({}, {}, {"k": {"from": [False], "to": [0]}})),
        ({}, {"k": {}}, ({"k": {}}, {}, {})),
        ({"o": {"k": {}}}, {"o": {}}, ({}, {"o.k": {}}, {})),
        ({"k": {}}, {"k": 1}, ({}, {}, {"k": {"from": {}, "to": 1}})),
        # an object that only gained a member is not itself removed
        ({"k": {}}, {"k": {"n": 1}}, ({"k.n": 1}, {}, {})),
        ({"k": 1}, {"k": 1.0}, ({}, {}, {})),
        ({"k": {}}, {"k": {}}, ({}, {}, {})),
    ],
)
def test_field_diff(a: dict[str, Any], b: dict[str, Any], expected: tuple[Any, ...]) -> None:
    assert spec_field_diff(a, b) == expected


def test_field_diff_expands_lists_when_asked() -> None:
    assert spec_field_diff({}, {"v": []}, expand_lists=True) == ({"v": []}, {}, {})
    assert spec_field_diff({"v": []}, {"v": ["x"]}, expand_lists=True) == (
        {"v[0]": "x"},
        {},
        {},
    )


@pytest.mark.parametrize("command", [["asset", "diff"], ["diff"]])
@pytest.mark.parametrize("new", [{"flag": 1}, {"flag": True, "extra": {}}])
def test_cli_asset_diffs_report_the_change(
    monkeypatch: pytest.MonkeyPatch, command: list[str], new: dict[str, Any]
) -> None:
    specs = {"1": {"flag": True}, "2": new}

    def fake(name: str, version: str) -> dict[str, Any]:
        return {"version": version, "spec_json": json.dumps(specs[version])}

    monkeypatch.setattr(asset_cli, "get_asset", fake)
    monkeypatch.setattr(diff_cli, "get_asset", fake)

    result = runner.invoke(app, [*command, "a@1", "a@2", "--output-format", "json"])

    assert json.loads(result.stdout)["identical"] is False, result.output


def test_prompt_diff_reports_a_boolean_that_became_a_number(db_path: Path) -> None:
    register_prompt_version("triage", "t", config={"stream": True}, db_path=db_path)
    register_prompt_version("triage", "t", config={"stream": 1}, db_path=db_path)

    result = runner.invoke(
        app, ["prompt", "diff", "triage@1", "triage@2", "--output-format", "json"]
    )

    assert result.exit_code == 1, result.output
    assert "config.stream" in json.loads(result.stdout)["changed"]


def test_api_asset_diff_reports_what_latest_meant(db_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    for version in ("1.4.0", "2.0.0", "1.4.1"):
        _register_model(db_path, version)
    client = TestClient(
        create_app(token="t" * 32, capsule_dir=db_path.parent, db_path=db_path, static_dir=None)
    )
    headers = {"host": "127.0.0.1:4321", "Authorization": "Bearer " + "t" * 32}

    url = "/api/assets/scorer/diff?from_version=2.0.0&to_version="
    newest = client.get(url + "latest", headers=headers).json()
    exact = client.get(url + "1.4.1", headers=headers).json()
    record = client.get("/api/assets/scorer/latest", headers=headers).json()

    assert "2.0.0" in newest["latest_notes"][0]
    assert "latest_notes" not in exact
    assert record["version"] == "1.4.1"  # unchanged: newest registration
    assert "2.0.0" in record["latest_note"]


def test_cli_says_when_latest_differs_from_the_latest_label(db_path: Path) -> None:
    for version in ("1.4.0", "2.0.0", "1.4.1"):
        _register_model(db_path, version)

    differs = runner.invoke(app, ["asset", "diff", "scorer@2.0.0", "scorer@latest"])
    exact = runner.invoke(app, ["asset", "diff", "scorer@2.0.0", "scorer@1.4.1"])
    inspected = runner.invoke(app, ["inspect", "scorer"])

    assert "1.4.1" in differs.stderr and "2.0.0" in differs.stderr
    assert exact.stderr == ""
    assert "2.0.0" in inspected.stderr


def test_cli_says_nothing_when_latest_agrees(db_path: Path) -> None:
    _register_model(db_path, "1.0.0")
    _register_model(db_path, "2.0.0")

    result = runner.invoke(app, ["asset", "diff", "scorer@1.0.0", "scorer@latest"])

    assert result.stderr == ""


def test_unified_diff_keeps_a_long_line_whole(db_path: Path) -> None:
    old, new = "word " * 40 + "old", "word " * 40 + "new"
    _register_model(db_path, "1.0.0", old)
    _register_model(db_path, "2.0.0", new)
    register_prompt_version("triage", old, db_path=db_path)
    register_prompt_version("triage", new, db_path=db_path)

    asset = runner.invoke(app, ["asset", "diff", "scorer@1.0.0", "scorer@2.0.0"])
    prompt = runner.invoke(app, ["prompt", "diff", "triage@1", "triage@2"])

    for result in (asset, prompt):
        assert result.exit_code == 1, result.output
        lines = result.stdout.rstrip("\n").split("\n")
        assert all(line[:1] in ("+", "-", "@", " ") for line in lines), result.stdout
        assert any(line.startswith("-") and old in line for line in lines)
        assert any(line.startswith("+") and new in line for line in lines)


def test_prompt_diff_keeps_a_line_holding_u2028_whole(db_path: Path) -> None:
    register_prompt_version("triage", "one\u2028two", db_path=db_path)
    register_prompt_version("triage", "one\u2028three", db_path=db_path)

    result = runner.invoke(app, ["prompt", "diff", "triage@1", "triage@2"])

    lines = result.stdout.split("\n")
    assert any(line.startswith("-") and "one\u2028two" in line for line in lines), lines
    assert any(line.startswith("+") and "one\u2028three" in line for line in lines), lines


@pytest.mark.parametrize(("selector", "noted"), [("latest", True), ("1.4.1", False)])
def test_eval_and_capture_check_say_which_version_latest_was(
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    selector: str,
    noted: bool,
) -> None:
    for version in ("2.0.0", "1.4.1"):
        _register_model(db_path, version)
    suites = [{"suite_name": "s", "passed": True, "asset_version": "1.4.1"}]
    monkeypatch.setattr(
        eval_cli, "run_evals", lambda name, version: {"passed": True, "suites": suites}
    )

    evaluated = runner.invoke(app, ["eval", "agent", f"scorer@{selector}"])
    check_asset_status(f"scorer@{selector}", ["development"], None, False, db_path=db_path)

    assert evaluated.exit_code == 0, evaluated.output
    assert ("the 'latest' label is 2.0.0" in evaluated.stderr) is noted
    assert ("the 'latest' label is 2.0.0" in caplog.text) is noted


def test_missing_asset_says_nothing_was_compared(db_path: Path) -> None:
    _register_model(db_path, "1.0.0")

    result = runner.invoke(app, ["asset", "diff", "scorer@1.0.0", "scorer@9.9.9"])

    assert result.exit_code == 2, result.output
    assert "Nothing was compared" in result.stderr


def test_label_list_marks_an_unregistered_target(db_path: Path) -> None:
    register_prompt_version("triage", "first", db_path=db_path)
    register_prompt_version("triage", "second", db_path=db_path)
    set_label("triage", "production", "2", db_path=db_path)
    set_label("triage", "staging", "1", db_path=db_path)
    unregister_asset("triage", "2", actor="t", db_path=db_path)

    records = {r["label"]: r for r in list_labels("triage", db_path=db_path)}
    table = runner.invoke(app, ["label", "list", "triage"], env={"COLUMNS": "200"})

    assert records["production"]["registered"] is False
    assert records["staging"]["registered"] is True
    assert records["latest"]["registered"] is True
    assert table.output.count("unregistered") == 1


def test_many_empty_containers_beside_many_fields() -> None:
    before: dict[str, object] = {f"empty{i}": {} for i in range(20_000)}
    before["filled"] = {}
    after: dict[str, object] = {f"field{i}": 1 for i in range(20_000)}
    after["filled"] = {"x": 1}

    added, removed, changed = spec_field_diff(before, after)

    assert len(added) == 20_001 and added["filled.x"] == 1
    assert len(removed) == 20_000 and "filled" not in removed
    assert changed == {}
