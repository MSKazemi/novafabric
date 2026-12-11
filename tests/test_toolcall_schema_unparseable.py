"""``nova validate --schemas`` counts tool-calls.jsonl lines it could not parse.

Before, a truncated or corrupt line was dropped from the report without a word:
"N records, all valid" could hide a record that was never checked.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

# tests/ is on pythonpath (pyproject); tests/ has no __init__.py.
from test_toolcall_schema_validation import _capsule_with_tool_calls, _record
from typer.testing import CliRunner

from novafabric.capture.schema_validation import _read_tool_calls, validate_capsule_tool_calls


def _append(cap: Path, text: str) -> None:
    with (cap / "tool-calls.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(text)


def test_clean_file_reports_zero_unparseable(tmp_path: Path) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [_record(), _record()])
    report = validate_capsule_tool_calls(cap)
    assert report.total == 2
    assert report.unparseable == 0


def test_truncated_and_non_object_lines_are_counted(tmp_path: Path) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [_record()])
    truncated = json.dumps(_record())[:40]
    _append(cap, truncated + "\n" + "[1, 2]\n" + '"a string"\n' + "\n   \n")
    report = validate_capsule_tool_calls(cap)
    assert report.total == 1  # only the object line is a record
    assert report.unparseable == 3  # blank and whitespace-only lines are not counted


def test_deeply_nested_line_is_counted(tmp_path: Path) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [])
    _append(cap, "[" * 200_000 + "]" * 200_000 + "\n")
    report = validate_capsule_tool_calls(cap)
    assert report.total == 0
    assert report.unparseable == 1


def test_missing_file_is_zero_not_an_error(tmp_path: Path) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [])
    (cap / "tool-calls.jsonl").unlink()
    report = validate_capsule_tool_calls(cap)
    assert (report.total, report.unparseable) == (0, 0)


def test_read_tool_calls_still_returns_the_record_list(tmp_path: Path) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [_record()])
    _append(cap, "{broken\n")
    records = _read_tool_calls(cap)
    assert isinstance(records, list)
    assert len(records) == 1


def _invoke(cap: Path, monkeypatch: pytest.MonkeyPatch, *extra: str):
    from novafabric.cli import validate
    from novafabric.cli.main import app

    # The fixture is not a full schema-valid capsule; only the --schemas report is under test.
    monkeypatch.setattr(validate, "_validate_capsule", lambda _cap: None)
    return CliRunner().invoke(app, ["validate", str(cap), "--schemas", *extra])


def _unparseable_counts(output: str) -> list[int]:
    """Every N in an "N unparseable line(s)" count line, with Rich wrapping undone.

    Matches the count line only: the gate legend under --fail-on-schema-violation
    ("exit 1 on violation or unparseable line") also contains the bare word.
    """
    flat = " ".join(output.split())
    return [int(n) for n in re.findall(r"(\d+) unparseable line\(s\), not checked", flat)]


def test_cli_names_the_unchecked_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [_record()])
    _append(cap, "{broken\n[1]\n")
    result = _invoke(cap, monkeypatch)
    assert result.exit_code == 0, result.output
    assert _unparseable_counts(result.output) == [2]
    assert "tool-calls.jsonl: 1 records" in result.output


def test_cli_clean_file_prints_no_unparseable_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [_record()])
    result = _invoke(cap, monkeypatch)
    assert result.exit_code == 0, result.output
    assert "tool-calls.jsonl: 1 records" in result.output  # the report did print
    assert _unparseable_counts(result.output) == []


def test_cli_report_only_stays_exit_0_with_unparseable_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without the gate an unparseable line is only counted (A74).
    cap = _capsule_with_tool_calls(tmp_path, [_record()])
    _append(cap, "{broken\n")
    result = _invoke(cap, monkeypatch)
    assert result.exit_code == 0, result.output
    assert _unparseable_counts(result.output) == [1]


def test_cli_gate_fails_on_an_unparseable_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A74: under --fail-on-schema-violation an unparseable line is a violation.
    # Every parsed record is valid, so only the unparseable line can fail it.
    cap = _capsule_with_tool_calls(tmp_path, [_record()])
    _append(cap, "{broken\n")
    result = _invoke(cap, monkeypatch, "--fail-on-schema-violation")
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1, result.output
    assert _unparseable_counts(result.output) == [1]
    assert "violation(s)" not in result.output  # no schema violation was found


def test_cli_gate_passes_a_clean_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [_record()])
    result = _invoke(cap, monkeypatch, "--fail-on-schema-violation")
    assert result.exit_code == 0, result.output
    assert "tool-calls.jsonl: 1 records" in result.output


def test_cli_gate_ignores_blank_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [_record()])
    _append(cap, "\n   \n")
    result = _invoke(cap, monkeypatch, "--fail-on-schema-violation")
    assert result.exit_code == 0, result.output
    assert "tool-calls.jsonl: 1 records" in result.output  # the report did print
    # No count line: blank lines are not counted. (The bare word is in the gate
    # legend, "exit 1 on violation or unparseable line", so it is not checked.)
    assert _unparseable_counts(result.output) == []
