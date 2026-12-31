"""A run whose capture lost a call cannot be shown to equal another run.

``capture-health.json`` counts the model and tool calls capture saw and could not
record. ``nova diff`` never read it, so two runs that each lost their only model
call compared two empty streams: "No differences found.", ``complete: true`` and
``--assert-no-regressions`` exit 0, whatever the lost calls asked or answered.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.diff._engine import DiffEngine
from novafabric.diff._format import format_github_annotations, format_text
from novafabric.serve.app import create_app

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ["src/novafabric/schemas/diff-report.schema.json", "schemas/diff-report.schema.json"]
TOKEN = "t" * 32


def _capsule(root: Path, run_id: str, health: Any = None, prompt: str | None = None) -> Path:
    d = root / run_id
    (d / "outputs").mkdir(parents=True)
    (d / "capsule.yaml").write_text(f"run_id: {run_id}\nstatus: success\n")
    calls = ""
    if prompt is not None:
        calls = json.dumps({
            "model_call_id": "m1",
            "parent_span_id": "root",
            "gen_ai.system": "openai",
            "gen_ai.request.model": "m",
            "gen_ai.request.messages": [{"role": "user", "content": prompt}],
        }) + "\n"
    (d / "model-calls.jsonl").write_text(calls)
    (d / "tool-calls.jsonl").write_text("")
    if health is not None:
        text = health if isinstance(health, str) else json.dumps(health)
        (d / "capture-health.json").write_text(text)
    return d


LOST_MODEL = {"dropped_events": {"model-calls.jsonl": 1}}
LOST_TOOL = {"dropped_events": {"tool-calls.jsonl": 2}}


def _gate(a: Path, b: Path, *extra: str) -> Any:
    return runner.invoke(app, ["diff", str(a), str(b), "--assert-no-regressions", *extra])


@pytest.mark.parametrize(
    ("health_a", "health_b", "expected"),
    [
        (LOST_MODEL, LOST_MODEL, {"a": {"model_calls": 1}, "b": {"model_calls": 1}}),
        (LOST_MODEL, None, {"a": {"model_calls": 1}}),
        (None, LOST_TOOL, {"b": {"tool_calls": 2}}),
        (None, {"uncertain_events": {"model-calls.jsonl": 3}},
         {"b": {"model_calls": 3, "model_calls_uncertain": 3}}),
    ],
)
def test_lost_calls_are_never_a_clean_pass(
    tmp_path: Path, health_a: Any, health_b: Any, expected: dict[str, Any]
) -> None:
    a, b = _capsule(tmp_path, "run-a", health_a), _capsule(tmp_path, "run-b", health_b)

    report = DiffEngine().compare(a, b)
    assert report.records_not_captured == expected
    assert report.is_complete is False
    document = report.as_dict()
    assert document["complete"] is False
    assert document["records_not_captured"] == expected
    for schema in SCHEMAS:
        Draft202012Validator(json.loads((ROOT / schema).read_text())).validate(document)

    result = _gate(a, b)
    assert result.exit_code == 2, result.output
    for side, counts in expected.items():
        count = counts.get("model_calls", counts.get("tool_calls"))
        kind = "model" if "model_calls" in counts else "tool"
        assert f"run {side.upper()}" in result.output
        assert f"{count} {kind} call(s)" in result.output


def test_every_format_says_records_are_missing(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "run-a", LOST_MODEL), _capsule(tmp_path, "run-b")
    report = DiffEngine().compare(a, b)

    text = format_text(report)
    assert "No differences found.\n" not in text + "\n"
    assert "incomplete" in text and "1 model call(s)" in text
    annotations = format_github_annotations(report)
    assert any(
        line.startswith("::warning") and "1 model call(s)" in line
        for line in annotations.splitlines()
    )
    assert "No differences found.\n" not in annotations + "\n"

    result = _gate(a, b, "--output-format", "json")
    assert result.exit_code == 2
    document = json.loads(result.stdout)
    assert document["assert_no_regressions"]["result"] == "cannot_compare"
    assert "1 model call(s)" in document["assert_no_regressions"]["reason"]


def test_api_diff_says_records_are_missing(tmp_path: Path) -> None:
    _capsule(tmp_path, "run-a", LOST_MODEL)
    _capsule(tmp_path, "run-b")
    client = TestClient(create_app(capsule_dir=tmp_path, token=TOKEN))

    response = client.get(
        "/api/diff",
        params={"run_a": "run-a", "run_b": "run-b"},
        headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["complete"] is False
    assert response.json()["records_not_captured"] == {"a": {"model_calls": 1}}


@pytest.mark.parametrize(
    "health",
    ["not json", "[]", {"dropped_events": {"model-calls.jsonl": "one"}}, "[" * 100_000],
)
def test_an_unreadable_report_does_not_read_as_nothing_lost(tmp_path: Path, health: Any) -> None:
    a, b = _capsule(tmp_path, "run-a", health), _capsule(tmp_path, "run-b")

    report = DiffEngine().compare(a, b)

    assert report.records_not_captured == {"a": {"report_unreadable": 1}}
    assert report.is_complete is False
    result = _gate(a, b)
    assert result.exit_code == 2
    assert "capture-health.json of run A" in result.output


def test_a_linked_report_is_not_followed_and_is_unreadable(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "run-a"), _capsule(tmp_path, "run-b")
    (tmp_path / "outside.json").write_text("{}")
    (a / "capture-health.json").symlink_to(tmp_path / "outside.json")

    assert DiffEngine().compare(a, b).records_not_captured == {"a": {"report_unreadable": 1}}


def test_a_difference_still_exits_1_and_names_the_loss(tmp_path: Path) -> None:
    a = _capsule(tmp_path, "run-a", LOST_MODEL, prompt="approve")
    b = _capsule(tmp_path, "run-b", prompt="deny")

    result = _gate(a, b)

    assert result.exit_code == 1, result.output
    assert "1 model call(s)" in result.output
    assert DiffEngine().compare(a, b).is_complete is True


@pytest.mark.parametrize(
    "health",
    [None, {"dropped_events": {}}, {"dropped_events": {"file_events.jsonl": 4}},
     {"tampered_entries": []}],
)
def test_a_run_that_lost_no_call_is_unchanged(tmp_path: Path, health: Any) -> None:
    a, b = _capsule(tmp_path, "run-a", health, "p"), _capsule(tmp_path, "run-b", prompt="p")

    report = DiffEngine().compare(a, b)

    assert report.records_not_captured == {}
    assert "records_not_captured" not in report.as_dict()
    assert report.is_complete is True
    assert _gate(a, b).exit_code == 0


def test_a_report_capture_could_not_write_does_not_read_as_nothing_lost(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "run-a"), _capsule(tmp_path, "run-b")
    with (a / "capsule.yaml").open("a") as manifest:
        manifest.write("metadata:\n  capture_health_not_written: 'could not be written'\n")

    assert DiffEngine().compare(a, b).records_not_captured == {"a": {"report_unreadable": 1}}
