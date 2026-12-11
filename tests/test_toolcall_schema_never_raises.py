"""Tool-call schema validation never raises on a hostile stored capsule (ADR-0128).

An absolute ``schema_ref`` with a NUL byte, or a deeply nested schema file or
tool-calls.jsonl line, used to escape ``compute_verdict`` (documented "never
raises"): ``nova validate --schemas`` crashed, and at capture the record got no
verdict at all — indistinguishable from "no schema declared".
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

# tests/ is on pythonpath (pyproject); tests/ has no __init__.py.
from test_toolcall_schema_validation import _capsule_with_tool_calls, _record

from novafabric.capture.schema_validation import (
    annotate_tool_call,
    compute_verdict,
    validate_capsule_tool_calls,
    write_back_verdicts,
)

_DEEP = 200_000


def _deep_json() -> str:
    return "[" * _DEEP + "]" * _DEEP


def test_good_schema_still_validates(tmp_path: Path) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [_record()])
    verdict = compute_verdict(_record(), cap, trusted=False)
    assert verdict is not None
    assert verdict["arguments_valid"] is True


@pytest.mark.parametrize("trusted", [True, False])
@pytest.mark.parametrize("ref", ["/etc/x\x00y.json", "extensions/a\x00b.json"])
def test_nul_byte_ref_is_unresolved_not_raised(
    tmp_path: Path, ref: str, trusted: bool
) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [])
    verdict = compute_verdict(
        _record(arguments_schema_ref=ref, result_schema_ref=None), cap, trusted=trusted
    )
    assert verdict is not None
    assert verdict["arguments_valid"] is None
    (err,) = verdict["errors"]
    assert err["keyword"] == "schema-unresolved"
    assert "NUL" in err["message"]


def test_deeply_nested_schema_file_is_unresolved_not_raised(tmp_path: Path) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [])
    (cap / "extensions" / "io.test" / "deep.schema.json").write_text(
        _deep_json(), encoding="utf-8"
    )
    rec = _record(arguments_schema_ref="extensions/io.test/deep.schema.json",
                  result_schema_ref=None)
    verdict = compute_verdict(rec, cap, trusted=False)
    assert verdict is not None
    assert verdict["arguments_valid"] is None
    assert verdict["errors"][0]["keyword"] == "schema-unresolved"
    assert "RecursionError" in verdict["errors"][0]["message"]


def test_capture_records_a_null_verdict_for_a_deep_schema(tmp_path: Path) -> None:
    # Before: annotate_tool_call swallowed the RecursionError and attached no
    # verdict, so the record read as if it had declared no schema.
    cap = _capsule_with_tool_calls(tmp_path, [])
    (cap / "extensions" / "io.test" / "deep.schema.json").write_text(
        _deep_json(), encoding="utf-8"
    )
    rec = _record(arguments_schema_ref="extensions/io.test/deep.schema.json",
                  result_schema_ref=None)
    annotate_tool_call(rec, cap)
    assert rec["schema_validation"]["arguments_valid"] is None


def test_capsule_report_with_nul_ref_does_not_raise(tmp_path: Path) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [
        _record(),
        _record(arguments_schema_ref="/x\x00y", result_schema_ref=None),
    ])
    report = validate_capsule_tool_calls(cap)
    assert report.total == 2
    assert report.unresolved == 1
    assert report.violations == []


def test_deeply_nested_tool_call_line_is_skipped_not_raised(tmp_path: Path) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [_record()])
    with (cap / "tool-calls.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(_deep_json() + "\n")
    report = validate_capsule_tool_calls(cap)
    assert report.total == 1


def test_write_back_keeps_a_deeply_nested_line_verbatim(tmp_path: Path) -> None:
    cap = _capsule_with_tool_calls(tmp_path, [_record()])
    deep = _deep_json()
    with (cap / "tool-calls.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(deep + "\n")
    assert write_back_verdicts(cap) == 1
    lines = (cap / "tool-calls.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines[1] == deep
    assert json.loads(lines[0])["schema_validation"]["arguments_valid"] is True
