"""ADR-0336 D1: a file being present never makes LLM08 or LLM09 PASS.

A replay policy says nothing about vector or embedding weaknesses, and a trace with a
span says nothing about misinformation. Present means SKIP; missing still FAILs.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.assure.checker import AssuranceChecker

from .test_assure_never_passes_without_evidence import _capsule, _status


def _span(**extra: object) -> str:
    return json.dumps({"span_id": "s1", **extra}) + "\n"


@pytest.mark.parametrize("mode", ["forensic", "mocked", "semantic", "5", "[]"])
def test_a_replay_policy_never_passes_llm08(tmp_path: Path, mode: str) -> None:
    assert _status(_capsule(tmp_path, replay__yaml=f"mode: {mode}\n"), "LLM08") == "SKIP"


@pytest.mark.parametrize("content", [None, "", "[]", "{}"], ids=["absent", "empty", "list", "map"])
def test_a_missing_replay_policy_still_fails_llm08(tmp_path: Path, content: str | None) -> None:
    assert _status(_capsule(tmp_path, replay__yaml=content), "LLM08") == "FAIL"


@pytest.mark.parametrize(
    "trace",
    [_span(status="ok"), _span(status="error"), _span(status="ok") * 10],
    ids=["ok", "error", "ten"],
)
def test_recorded_spans_never_pass_llm09(tmp_path: Path, trace: str) -> None:
    assert _status(_capsule(tmp_path, trace__jsonl=trace), "LLM09") == "SKIP"


@pytest.mark.parametrize("trace", [None, "", "{}\n"], ids=["absent", "empty", "not-a-span"])
def test_a_trace_without_spans_still_fails_llm09(tmp_path: Path, trace: str | None) -> None:
    assert _status(_capsule(tmp_path, trace__jsonl=trace), "LLM09") == "FAIL"


def test_the_unassessed_categories_are_named(tmp_path: Path) -> None:
    report = AssuranceChecker().check_all(_capsule(tmp_path))
    assert report.not_assessed == ["LLM01", "LLM08", "LLM09"]
    assert report.pass_count == 7
    messages = {r.check_id: r.message for r in report.results}
    assert "not assessed" in messages["LLM08"]
    assert "not assessed" in messages["LLM09"]
