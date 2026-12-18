"""``complete`` in the diff report: whether its verdict is conclusive.

``has_changes: false`` only means that no change was found. ``complete`` is always
present and is ``DiffReport.is_complete``: false exactly when
``--assert-no-regressions`` would exit 2 because the comparison establishes no
verdict, whatever the reason.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.diff import DiffEngine, _align
from novafabric.serve.app import create_app

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ["src/novafabric/schemas/diff-report.schema.json", "schemas/diff-report.schema.json"]
TOKEN = "t" * 32
BROKEN = "not json\n"


def _line(prompt: str, number: float = 0) -> str:
    record = {
        "model_call_id": f"MC-{prompt}-{number!r}",
        "parent_span_id": "root",
        "gen_ai.system": "openai",
        "gen_ai.request.model": "m",
        "gen_ai.request.messages": [{"role": "user", "content": prompt, "n": number}],
    }
    return json.dumps(record) + "\n"


def _withheld(key_id: str) -> str:
    """A call whose content was withheld; digests under two keys cannot be compared."""
    record = {
        "model_call_id": f"MC-{key_id}",
        "parent_span_id": "root",
        "gen_ai.system": "openai",
        "gen_ai.request.model": "m",
        "otlp.content_withheld": {
            "messages": {"digest": {"key_id": key_id, "digest": "A" * 64}}
        },
    }
    return json.dumps(record) + "\n"


ONE_KEY, OTHER_KEY = "0123456789ABCDEF", "FEDCBA9876543210"

#: name -> (run A lines, run B lines, over the work limit, has_changes, complete)
CASES: dict[str, tuple[str, str, bool, bool, bool]] = {
    "same": (_line("p"), _line("p"), False, False, True),
    "differs": (_line("p"), _line("q"), False, True, True),
    "malformed-nothing-listed": (_line("p") + BROKEN, _line("p"), False, False, False),
    "malformed-with-a-change": (_line("p") + BROKEN, _line("q"), False, True, False),
    "not-comparable-nothing-listed": (
        _withheld(ONE_KEY),
        _withheld(OTHER_KEY),
        False,
        False,
        False,
    ),
    # The gate reports the change (exit 1), so this verdict is conclusive.
    "not-comparable-with-a-change": (
        _withheld(ONE_KEY) + _line("p"),
        _withheld(OTHER_KEY) + _line("q"),
        False,
        True,
        True,
    ),
    "approximate-nothing-listed": (
        _line("p", 1) + _line("p", 1.0),
        _line("p", 1.0) + _line("p", 1),
        True,
        False,
        False,
    ),
    # Two calls a side: a lone root span on each side is paired by span, not aligned.
    "approximate-with-a-change": (
        _line("p") + _line("r"),
        _line("q") + _line("r"),
        True,
        True,
        True,
    ),
}


@pytest.fixture(params=list(CASES))
def case(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, bool, bool, bool]:
    """``(capsule_a, capsule_b, approximate, has_changes, complete)``."""
    return _case(request.param, tmp_path, monkeypatch)


def _case(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, bool, bool, bool]:
    lines_a, lines_b, over_the_limit, has_changes, complete = CASES[name]
    if over_the_limit:
        monkeypatch.setattr(_align, "MAX_MATCH_WORK", 0)
    for run_id, lines in (("run-a", lines_a), ("run-b", lines_b)):
        (tmp_path / run_id).mkdir()
        (tmp_path / run_id / "capsule.yaml").write_text(yaml.safe_dump({"run_id": run_id}))
        (tmp_path / run_id / "model-calls.jsonl").write_text(lines)
    return tmp_path / "run-a", tmp_path / "run-b", over_the_limit, has_changes, complete


def _assert_document(
    document: dict[str, Any], approximate: bool, has_changes: bool, complete: bool
) -> None:
    assert document["has_changes"] is has_changes
    assert document["complete"] is complete
    assert ("approximate_alignment" in document) is approximate
    assert "comparison_incomplete" not in document


def test_the_report_and_cli_json_say_whether_the_verdict_is_conclusive(
    case: tuple[Path, Path, bool, bool, bool],
) -> None:
    cap_a, cap_b, approximate, has_changes, complete = case
    report = DiffEngine().compare(cap_a, cap_b)
    assert report.is_complete is complete
    _assert_document(report.as_dict(), approximate, has_changes, complete)

    result = CliRunner().invoke(app, ["diff", str(cap_a), str(cap_b), "--json"])
    assert result.exit_code == 0
    document = json.loads(result.stdout)
    _assert_document(document, approximate, has_changes, complete)

    # The rule itself: the gate answers "cannot compare" exactly when not complete.
    gate = CliRunner().invoke(
        app, ["diff", str(cap_a), str(cap_b), "--assert-no-regressions"]
    )
    assert gate.exit_code == (2 if not complete else 1 if has_changes else 0), gate.stderr
    assert ("cannot compare" in gate.stderr) is not complete
    for schema in SCHEMAS:
        Draft202012Validator(json.loads((ROOT / schema).read_text())).validate(document)


@pytest.mark.parametrize(
    ("name", "complete", "exit_code"),
    [
        ("same", True, 0),  # the control
        ("malformed-nothing-listed", False, 2),
        ("approximate-nothing-listed", False, 2),
        ("not-comparable-nothing-listed", False, 2),
    ],
    ids=["control", "skipped-record-lines", "approximate", "content-not-comparable"],
)
def test_every_reason_for_no_verdict_is_not_complete_and_exits_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    complete: bool,
    exit_code: int,
) -> None:
    """``complete`` and the gate agree, for each reason a comparison has no verdict."""
    cap_a, cap_b, *_ = _case(name, tmp_path, monkeypatch)
    result = CliRunner().invoke(
        app, ["diff", str(cap_a), str(cap_b), "--assert-no-regressions", "--json"]
    )
    document = json.loads(result.stdout)
    assert document["has_changes"] is False
    assert document["complete"] is complete
    assert result.exit_code == exit_code


def test_the_api_says_whether_the_verdict_is_conclusive(
    case: tuple[Path, Path, bool, bool, bool],
) -> None:
    cap_a, _, approximate, has_changes, complete = case
    api = create_app(
        token=TOKEN, capsule_dir=cap_a.parent, db_path=cap_a.parent / "r.db", static_dir=None
    )
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
    with TestClient(api) as client:
        for query in ("", "&limit=1"):
            response = client.get(f"/api/diff?run_a=run-a&run_b=run-b{query}", headers=headers)
            assert response.status_code == 200
            _assert_document(response.json(), approximate, has_changes, complete)


@pytest.mark.parametrize("schema", SCHEMAS)
def test_both_schemas_declare_the_fields_as_optional(schema: str) -> None:
    """Optional: a report written before them must still validate."""
    document = json.loads((ROOT / schema).read_text())
    assert document["properties"]["complete"]["type"] == "boolean"
    assert document["properties"]["approximate_alignment"]["type"] == "array"
    assert not {"complete", "approximate_alignment"} & set(document["required"])
