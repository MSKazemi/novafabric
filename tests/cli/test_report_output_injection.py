"""Capsule text must stay text in CSV, Markdown and terminal output."""

from __future__ import annotations

from novafabric.cli.query import _format_table
from novafabric.cli.view import _render_csv
from novafabric.lineage.analytics.insights import InsightsReport
from novafabric.serve.reports import rows_to_csv

FORMULA = '=HYPERLINK("http://x.invalid","a")'


def test_csv_formula_cells_are_neutralized() -> None:
    for out in (
        rows_to_csv(["a"], [{"a": FORMULA}]),
        _render_csv(["a"], [{"a": FORMULA}]),
    ):
        assert out.splitlines()[1].startswith("\"'=HYPERLINK")


def test_csv_plain_text_and_numbers_are_unchanged() -> None:
    row = {"a": "agent-1", "b": -5, "c": -0.5}
    assert rows_to_csv(["a", "b", "c"], [row]).splitlines()[1] == "agent-1,-5,-0.5"
    assert _render_csv(["a", "b", "c"], [row]).splitlines()[1] == "agent-1,-5,-0.5"


def test_table_cells_do_not_emit_control_characters() -> None:
    out = _format_table(["m"], [{"m": "a\x1b[2J\nforged"}])
    assert "\x1b" not in out
    assert len(out.splitlines()) == 3
    assert "a\\x1b[2J\\nforged" in out
    assert "gpt-4o é" in _format_table(["m"], [{"m": "gpt-4o é"}])


def _report(ref: str) -> InsightsReport:
    return InsightsReport(
        node_counts_by_kind={ref: 1},
        edge_counts_by_type={ref: 1},
        top_hubs=[],
        articulation_points=[],
        communities=[[ref, ref]],
        orphan_nodes=[ref],
        orphan_total=1,
        cost_hotspots=[{"ref": ref, "cost_usd": 1.0}],
        cost_note="",
        health={},
        sampled=False,
    )


def test_insights_markdown_keeps_references_literal() -> None:
    hostile = "x|y\n# forged <img src=//x.invalid> [c](javascript:alert(1)) \x1b[2J"
    out = _report(hostile).to_markdown()
    assert "<img" not in out
    assert "\n# forged" not in out
    assert "[c](" not in out
    assert "\x1b" not in out


def test_insights_markdown_leaves_ordinary_references_readable() -> None:
    assert "- asset:my_model@1.0: 1.0000 USD" in _report("asset:my_model@1.0").to_markdown()
