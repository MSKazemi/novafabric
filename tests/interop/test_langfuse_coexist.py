"""The comparison the live check ``coexist`` makes: one run, seen by Langfuse and by a capsule.

The rows and capsule files here are a STAND-IN, written by hand. A pass says that the
comparison rejects a wrong picture, not that Langfuse or its SDK behave like this; only
``integrations/langfuse/live/check.py`` against a real Langfuse says that.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
TRACE_ID = "ab" * 16
RUN_ID = "01MADEUPRUN000000000000000"


@pytest.fixture(scope="module")
def check() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "langfuse_live_check_coexist", REPO / "integrations/langfuse/live/check.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _call(model: str, status: str, tokens: tuple[int, int] | None) -> dict[str, Any]:
    """A model-call record; as capture writes it, no count means no field."""
    counts = {} if tokens is None else {
        "gen_ai.usage.input_tokens": tokens[0],
        "gen_ai.usage.output_tokens": tokens[1],
    }
    return {"gen_ai.response.model": model, "status": status, **counts}


def _row(kind: str, **fields: Any) -> dict[str, Any]:
    return {"type": kind, "traceId": TRACE_ID, "level": "DEFAULT", "name": kind, **fields}


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    """The records of a run with a failed model call and a failed tool call."""
    folder = tmp_path / RUN_ID
    folder.mkdir()
    streams = {
        "model-calls.jsonl": [_call("good", "success", (120, 30)), _call("bad", "error", None)],
        "tool-calls.jsonl": [
            {"tool_name": "look_up", "status": "success"},
            {"tool_name": "look_up_broken", "status": "error"},
        ],
    }
    for name, records in streams.items():
        text = "".join(json.dumps(record) + "\n" for record in records)
        (folder / name).write_text(text, encoding="utf-8")
    return folder


@pytest.fixture
def rows() -> list[dict[str, Any]]:
    """What Langfuse's API would list for the same run."""
    return [
        _row("SPAN", name="support-agent"),
        _row("GENERATION", model="good", usageDetails={"input": 120, "output": 30}),
        _row("GENERATION", model="bad", level="ERROR", usageDetails={}),
        _row("TOOL", name="look_up"),
        _row("TOOL", name="look_up_broken", level="ERROR"),
    ]


def test_the_same_run_seen_by_both_passes(
    check: ModuleType, capsule: Path, rows: list[dict[str, Any]]
) -> None:
    check.compare_coexistence(capsule, rows, TRACE_ID, (2, 2))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda rows: rows.pop(2), "model calls"),
        (lambda rows: rows.append(dict(rows[1])), "model calls"),
        (lambda rows: rows[2].update(level="DEFAULT"), "model calls"),
        (lambda rows: rows[1].update(usageDetails={"input": 1, "output": 30}), "model calls"),
        (lambda rows: rows.pop(), "tool calls"),
        (lambda rows: rows[0].update(traceId="cd" * 16), "traces of the rows"),
    ],
)
def test_a_picture_that_differs_is_refused(
    check: ModuleType,
    capsule: Path,
    rows: list[dict[str, Any]],
    change: Any,
    message: str,
) -> None:
    change(rows)
    with pytest.raises(AssertionError, match=message):
        check.compare_coexistence(capsule, rows, TRACE_ID, (2, 2))


def test_two_empty_records_do_not_count_as_agreement(check: ModuleType, tmp_path: Path) -> None:
    folder = tmp_path / RUN_ID
    folder.mkdir()
    (folder / "model-calls.jsonl").write_text("", encoding="utf-8")
    (folder / "tool-calls.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(AssertionError, match="number of calls"):
        check.compare_coexistence(folder, [], TRACE_ID, (1, 1))


def test_a_trace_id_in_the_capsule_refutes_that_the_two_are_unlinked(
    check: ModuleType, capsule: Path, rows: list[dict[str, Any]]
) -> None:
    (capsule / "outputs").mkdir()
    (capsule / "outputs" / "stdout.txt").write_text(f"trace {TRACE_ID}\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="trace id in the capsule"):
        check.compare_coexistence(capsule, rows, TRACE_ID, (2, 2))


def test_a_run_id_in_langfuse_refutes_that_the_two_are_unlinked(
    check: ModuleType, capsule: Path, rows: list[dict[str, Any]]
) -> None:
    rows[0]["metadata"] = {"run": RUN_ID}
    with pytest.raises(AssertionError, match="run id in Langfuse"):
        check.compare_coexistence(capsule, rows, TRACE_ID, (2, 2))


def test_the_readme_names_every_check_of_the_live_check(check: ModuleType) -> None:
    page = (REPO / "integrations/langfuse/README.md").read_text(encoding="utf-8")
    assert "`coexist`" in page
    assert [name for name, _, _ in check.CHECKS].count("coexist") == 1


def test_coexist_runs_before_the_check_that_adds_a_project(check: ModuleType) -> None:
    """The earlier checks count rows without content; this one's traces hold content."""
    names = [name for name, _, _ in check.CHECKS]
    assert names.index("no-content") < names.index("one-trace-per-run") < names.index("coexist")
    assert names.index("coexist") < names.index("two-projects")
