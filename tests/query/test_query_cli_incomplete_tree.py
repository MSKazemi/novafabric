"""`nova query` table output must not render an incomplete tree as whole (ADR-0233).

The JSON result carries the ``tree_scope`` block; the table used to drop it,
so a ``--scope tree`` answer over a capsule tree still filling read as
complete. The warning goes to stderr so the table on stdout is unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli import query as query_cli
from novafabric.cli.main import app

runner = CliRunner()


def _canned_result(tree_scope: dict[str, Any] | None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "columns": ["runs"],
        "rows": [{"runs": 2}],
        "row_count": 1,
        "truncated": False,
        "time_window": {"since": "2026-01-01T00:00:00Z", "until": "2026-01-02T00:00:00Z"},
        "index": {"capsule_count": 2, "engine": "test"},
    }
    if tree_scope is not None:
        result["tree_scope"] = tree_scope
    return result


def _patch(monkeypatch: pytest.MonkeyPatch, result: dict[str, Any]) -> None:
    monkeypatch.setattr(query_cli, "run_query", lambda *args, **kwargs: result)


def _query(capsule_dir: Path, *extra: str) -> Any:
    return runner.invoke(
        app,
        [
            "query", "--select", "count() AS runs", "--scope", "tree",
            "--capsule-dir", str(capsule_dir), *extra,
        ],
    )


def test_incomplete_tree_is_named_on_stderr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch(
        monkeypatch,
        _canned_result(
            {
                "scope": "tree",
                "capsules_selected": 2,
                "expansion_truncated": True,
                "complete": False,
                "incomplete_reasons": ["parent2: 2 of 3 children have arrived"],
            }
        ),
    )

    result = _query(tmp_path)

    assert result.exit_code == 0, result.output
    assert "Warning: tree scope is incomplete" in result.stderr
    assert "parent2: 2 of 3 children have arrived" in result.stderr
    assert "capsule cap" in result.stderr
    assert "Warning" not in result.stdout
    assert "runs" in result.stdout  # the table itself is still printed


def test_complete_tree_and_node_scope_stay_silent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch(
        monkeypatch,
        _canned_result(
            {
                "scope": "tree",
                "capsules_selected": 2,
                "expansion_truncated": False,
                "complete": True,
                "incomplete_reasons": [],
            }
        ),
    )
    result = _query(tmp_path)
    assert result.exit_code == 0, result.output
    assert "Warning:" not in result.stderr

    # Default node scope: no tree_scope block at all.
    _patch(monkeypatch, _canned_result(None))
    result = _query(tmp_path)
    assert result.exit_code == 0, result.output
    assert "Warning:" not in result.stderr


def test_json_output_carries_the_flag_and_gets_no_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch(
        monkeypatch,
        _canned_result({"scope": "tree", "complete": False, "incomplete_reasons": ["x"]}),
    )

    result = _query(tmp_path, "--json")

    assert result.exit_code == 0, result.output
    assert "Warning:" not in result.stderr
    assert json.loads(result.stdout)["tree_scope"]["complete"] is False


def test_incomplete_tree_without_reasons_still_warns() -> None:
    note = query_cli._incomplete_tree_note({"tree_scope": {"complete": False}})
    assert note == "tree scope is incomplete: no reason recorded"


@pytest.mark.parametrize(
    "result",
    [
        {},
        {"tree_scope": None},
        {"tree_scope": "not-a-block"},
        {"tree_scope": {"complete": True, "incomplete_reasons": ["ignored"]}},
        {"tree_scope": {"incomplete_reasons": ["missing complete key"]}},
    ],
)
def test_no_note_unless_the_block_says_incomplete(result: dict[str, Any]) -> None:
    assert query_cli._incomplete_tree_note(result) is None
