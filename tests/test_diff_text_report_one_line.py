"""Capsule-recorded values print on one line in the ``nova diff`` text report.

Run ids, span ids, tool names, output paths, replay placeholder kinds and
environment values come from capsule files the recorded run controls. Before
this fix only the ``First divergence`` line passed them through
``novafabric._oneline.one_line``; every other line printed them raw, so a tool
name holding ``"\\nNo differences found."`` forged a verdict line and an ESC
reached the terminal. The ``json`` report keeps the raw values.
"""

from __future__ import annotations

import json

from novafabric._oneline import PATH_LIMIT
from novafabric.diff._format import format_json, format_text, malformed_line_messages
from novafabric.diff._report import DiffReport

FORGED = "x\nNo differences found."
ESC = "evil\x1b[2J\x1b]0;title\x07"


def _report(**fields: object) -> DiffReport:
    report = DiffReport(run_a_id="RUN-A", run_b_id="RUN-B")
    for name, value in fields.items():
        setattr(report, name, value)
    return report


def _forged_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip() == "No differences found."]


def test_tool_name_with_newline_cannot_forge_the_verdict_line() -> None:
    report = _report(
        tool_call_pairs=[
            {"changed": True, "tool_name": FORGED},
            {"added": True, "tool_name": FORGED},
            {"removed": True, "tool_name": FORGED},
        ]
    )
    text = format_text(report)
    assert report.has_changes
    assert _forged_lines(text) == []
    assert "  ~ x?No differences found." in text.splitlines()
    assert "  + x?No differences found. (added)" in text.splitlines()
    assert "  - x?No differences found. (removed)" in text.splitlines()


def test_span_ids_output_paths_and_run_ids_are_one_line() -> None:
    report = _report(
        run_a_id=FORGED,
        run_b_id=ESC,
        model_call_pairs=[
            {"changed": True, "span_id": FORGED},
            {"added": True, "span_id": ESC},
            {"removed": True, "span_id": FORGED},
        ],
        output_changes=[{"path": "outputs/" + FORGED, "before_hash": None, "after_hash": "h"}],
    )
    text = format_text(report)
    assert _forged_lines(text) == []
    assert "\x1b" not in text and "\x07" not in text
    lines = text.splitlines()
    assert lines[0] == "Diff: x?No differences found. → evil?[2J?]0;title?"
    assert "  ~ outputs/x?No differences found." in lines


def test_placeholder_kind_and_environment_values_are_one_line() -> None:
    report = _report(
        model_call_pairs=[
            {"changed": True, "span_id": "S1", "replay_placeholder_b": FORGED},
        ],
        env_changes=[
            {"field": "python.version", "before": "3.12.0", "after": FORGED, "severity": "minor"}
        ],
    )
    text = format_text(report)
    assert _forged_lines(text) == []
    assert "  ~ call at span S1 (replay placeholder: x?No differences found., not recorded)" in (
        text.splitlines()
    )
    # repr() already escaped the newline; the env line is still one line and unchanged
    # for ordinary values.
    assert "  ~ python.version: '3.12.0' → 'x\\nNo differences found.'" in text.splitlines()


def test_ordinary_values_print_exactly_as_before() -> None:
    report = _report(
        model_call_pairs=[{"changed": True, "span_id": "span-1"}],
        tool_call_pairs=[{"removed": True, "tool_name": "search"}],
        output_changes=[{"path": "outputs/reports/[bold]x.txt"}],
        env_changes=[{"field": "host.os", "before": "linux", "after": None}],
    )
    assert format_text(report).splitlines() == [
        "Diff: RUN-A → RUN-B",
        "  changed=3  added=0  removed=1",
        "  First divergence: none in model or tool calls",
        "",
        "Environment:",
        "  ~ host.os: 'linux' → None",
        "Model calls:",
        "  ~ call at span span-1",
        "Tool calls:",
        "  - search (removed)",
        "Outputs:",
        "  ~ outputs/reports/[bold]x.txt",
    ]


def test_long_values_are_capped() -> None:
    long_name = "t" * 500
    long_path = "outputs/" + "p" * 500
    report = _report(
        tool_call_pairs=[{"changed": True, "tool_name": long_name}],
        output_changes=[{"path": long_path}],
    )
    lines = format_text(report).splitlines()
    tool_line = next(line for line in lines if line.startswith("  ~ t"))
    path_line = next(line for line in lines if line.startswith("  ~ outputs/"))
    assert tool_line == "  ~ " + "t" * 79 + "…"
    assert len(path_line) == len("  ~ ") + PATH_LIMIT
    assert path_line.endswith("…")


def test_malformed_line_messages_show_run_ids_on_one_line() -> None:
    report = _report(run_b_id=FORGED)
    report.skipped_malformed_lines["b"]["tool_calls"] = 1
    messages = malformed_line_messages(report)
    assert len(messages) == 1
    assert "\n" not in messages[0]
    assert "(x?No differences found.)" in messages[0]


def test_json_report_keeps_the_raw_values() -> None:
    report = _report(tool_call_pairs=[{"changed": True, "tool_name": FORGED}], run_a_id=ESC)
    doc = json.loads(format_json(report))
    assert doc["run_a_id"] == ESC
    assert doc["sections"]["tool_calls"]["pairs"][0]["tool_name"] == FORGED
