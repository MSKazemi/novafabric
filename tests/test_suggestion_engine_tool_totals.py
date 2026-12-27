"""The two-call minimum for a tool applies to the total over the scanned capsules."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.registry.suggestion_engine import SuggestionEngine


def _capsules(base: Path, calls: list[int], tool: str = "db_write") -> None:
    for number, count in enumerate(calls):
        capsule = base / f"run-{number}"
        capsule.mkdir(parents=True)
        (capsule / "capsule.yaml").write_text(
            json.dumps({"run_id": capsule.name, "command": []})
        )
        (capsule / "tool-calls.jsonl").write_text(
            "".join(json.dumps({"tool_name": tool}) + "\n" for _ in range(count))
        )


@pytest.mark.parametrize(
    ("calls", "total"), [([1, 1, 1, 1, 1, 1], 6), ([1, 2, 1, 1], 5), ([1, 1], 2)]
)
def test_calls_are_added_up_before_the_minimum(
    tmp_path: Path, calls: list[int], total: int
) -> None:
    _capsules(tmp_path, calls)
    [found] = SuggestionEngine().analyze_recent(tmp_path)
    assert (found.detected_name, found.call_count) == ("db_write", total)
    assert len(found.evidence) == len(calls)


def test_one_call_in_all_is_not_suggested(tmp_path: Path) -> None:
    _capsules(tmp_path, [1])
    assert SuggestionEngine().analyze_recent(tmp_path) == []


def test_calls_outside_the_scanned_capsules_do_not_count(tmp_path: Path) -> None:
    _capsules(tmp_path, [1, 1])
    assert SuggestionEngine().analyze_recent(tmp_path, limit=1) == []


@pytest.mark.parametrize(("count", "suggested"), [(1, False), (2, True)])
def test_a_single_capsule_keeps_the_minimum(
    tmp_path: Path, count: int, suggested: bool
) -> None:
    _capsules(tmp_path, [count])
    assert bool(SuggestionEngine().analyze(tmp_path / "run-0")) is suggested
