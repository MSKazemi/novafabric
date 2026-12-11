"""ADR-0148 D2 / NF-165 — a tool-call record that is not an object is refused.

Before the fix, ``compute_schema_impact`` tested ``"arguments" in record`` on whatever the
document held. On a string that is a substring search: ``"no arguments"`` passed it and then
crashed on ``record.get`` (a traceback from ``nova toolschema impact``), while ``"x"`` failed
it and was skipped silently, so the report under-counted the runs it was given.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.supplychain.toolschema.impact import compute_schema_impact

_SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string"}},
    "required": ["query"],
}


def _schema_file(tmp_path: Path) -> Path:
    path = tmp_path / "new_schema.json"
    path.write_text(json.dumps(_SCHEMA))
    return path


def test_object_records_are_still_checked(tmp_path: Path) -> None:
    report = compute_schema_impact(
        tool_id="t",
        new_schema_path=_schema_file(tmp_path),
        tool_calls=[
            {"run_id": "ok", "arguments": {"query": "q"}},
            {"run_id": "bad", "arguments": {}},
        ],
    )
    assert report.checked == 2
    assert [b.run_id for b in report.broken_run_ids] == ["bad"]


@pytest.mark.parametrize(
    "record",
    [
        "a record mentioning arguments",  # passed the substring test, then crashed
        "x",  # failed the substring test and was skipped silently
        ["arguments"],  # list membership passed, then crashed
        None,
        7,
    ],
)
def test_non_object_record_is_refused(tmp_path: Path, record: object) -> None:
    with pytest.raises(ValueError, match=r"tool_calls\[1\] is .*not an object"):
        compute_schema_impact(
            tool_id="t",
            new_schema_path=_schema_file(tmp_path),
            tool_calls=[{"run_id": "ok", "arguments": {"query": "q"}}, record],  # type: ignore[list-item]
        )


def test_empty_list_is_not_refused(tmp_path: Path) -> None:
    report = compute_schema_impact(
        tool_id="t", new_schema_path=_schema_file(tmp_path), tool_calls=[]
    )
    assert report.checked == 0
    assert report.broken_run_ids == []


@pytest.mark.parametrize("record", ["a record mentioning arguments", "x", ["arguments"]])
def test_cli_exits_2_on_a_non_object_record(tmp_path: Path, record: object) -> None:
    calls = tmp_path / "calls.json"
    calls.write_text(json.dumps({"tool_id": "t", "tool_calls": [record]}))

    result = CliRunner().invoke(
        app,
        ["toolschema", "impact", str(calls), "--new-schema", str(_schema_file(tmp_path))],
    )

    # exit 2 from typer.Exit, not exit 1 from an AttributeError traceback
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2
    assert "not an object" in result.output
