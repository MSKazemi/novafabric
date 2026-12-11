# Copyright 2024 NovaFabric Contributors
# SPDX-License-Identifier: Apache-2.0
"""``nova replay-equivalence check --mode edit`` documents what it reports (A82).

The distance is a Levenshtein edit distance, but ``divergent_steps`` are compared
by position, so one inserted call marks every later step divergent. The CLI
reference, ``--help`` and the engine must say so, and the documented example
must be what the engine returns.
"""

from __future__ import annotations

import re
from pathlib import Path

import typer

from novafabric.replay.equivalence import MatchMode, ToolCall, compare

ROOT = Path(__file__).resolve().parents[2]
CLI_REFERENCE = ROOT / "docs" / "cli-reference.md"
POSITIONAL = "compared by position, so an inserted or removed call marks every later step divergent"


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _section(text: str) -> str:
    start = text.index("### nova replay-equivalence check")
    end = text.index("\n### ", start + 1)
    return text[start:end]


def test_cli_reference_says_edit_steps_are_positional() -> None:
    section = _flat(_section(CLI_REFERENCE.read_text(encoding="utf-8")))
    assert "`divergent_steps` are compared by position" in section
    assert "an inserted or removed call marks every later step divergent" in section
    assert "future design" in section


def test_mode_help_says_edit_steps_are_positional() -> None:
    from novafabric.cli.replay_equivalence import app

    group = typer.main.get_command(app)
    check = group.commands["check"]  # type: ignore[attr-defined]
    mode = next(p for p in check.params if p.name == "mode")
    assert POSITIONAL in _flat(mode.help or "")


def test_engine_docstring_says_edit_steps_are_positional() -> None:
    doc = _flat(compare.__doc__ or "")
    assert "compared by position" in doc
    assert "an inserted or removed call marks every later step divergent" in doc


def test_documented_example_is_what_the_engine_returns() -> None:
    # "one inserted call at the start of a 3-call run: distance 0.25, four divergent steps"
    base = [ToolCall("a"), ToolCall("b"), ToolCall("c")]
    replay = [ToolCall("x"), *base]
    verdict = compare(base, replay, mode=MatchMode.edit)
    assert verdict.distance == 0.25
    assert len(verdict.divergent_steps) == 4
    section = _flat(_section(CLI_REFERENCE.read_text(encoding="utf-8")))
    assert "distance `0.25`, four divergent steps" in section
