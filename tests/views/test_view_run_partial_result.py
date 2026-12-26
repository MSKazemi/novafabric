"""`nova view run` must not render a partial result as complete (ADR-0130 I2, ADR-0233).

The JSON result carries ``truncated`` and ``tree_scope``; the table and CSV
renders used to drop both, so a CSV cut at the view's limit, or a tree still
filling, read as the whole answer. The warnings go to stderr so CSV on stdout
stays machine-readable.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import pytest
from typer.testing import CliRunner

from novafabric.cli import view as view_cli
from novafabric.cli.main import app

runner = CliRunner()

CapsuleFactory = Callable[..., Path]
RecordFactory = Callable[..., dict[str, Any]]


def _save_grouped(views_dir: Path, *extra: str) -> None:
    result = runner.invoke(
        app,
        [
            "view", "save", "runs-by-model",
            "--select", "count() AS runs",
            "--group-by", "model",
            "--views-dir", str(views_dir),
            *extra,
        ],
    )
    assert result.exit_code == 0, result.output


def _run(views_dir: Path, capsule_dir: Path, *extra: str) -> Any:
    return runner.invoke(
        app,
        [
            "view", "run", "runs-by-model",
            "--views-dir", str(views_dir),
            "--capsule-dir", str(capsule_dir),
            *extra,
        ],
    )


def _three_models(make_capsule: CapsuleFactory, model_call: RecordFactory) -> None:
    for i, model in enumerate(("m1", "m2", "m3"), start=1):
        make_capsule(f"run-{i}", model_calls=[model_call(model=model)])


def test_truncated_csv_warns_on_stderr_and_keeps_stdout_clean(
    make_capsule: CapsuleFactory,
    capsule_dir: Path,
    views_dir: Path,
    model_call: RecordFactory,
) -> None:
    _three_models(make_capsule, model_call)
    _save_grouped(views_dir, "--limit", "1")

    result = _run(views_dir, capsule_dir, "--format", "csv")

    assert result.exit_code == 0, result.output
    lines = result.stdout.strip().splitlines()
    assert lines[0] == "model,runs"
    assert len(lines) == 2  # header + the one row the limit kept
    assert "Warning" not in result.stdout
    assert "truncated to 1 row(s)" in result.stderr


def test_untruncated_csv_has_no_warning(
    make_capsule: CapsuleFactory,
    capsule_dir: Path,
    views_dir: Path,
    model_call: RecordFactory,
) -> None:
    _three_models(make_capsule, model_call)
    _save_grouped(views_dir)

    result = _run(views_dir, capsule_dir, "--format", "csv")

    assert result.exit_code == 0, result.output
    assert len(result.stdout.strip().splitlines()) == 4  # header + 3 models
    assert "Warning:" not in result.stderr


def _canned_result(tree_scope: dict[str, Any] | None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "columns": ["runs"],
        "rows": [{"runs": 2}],
        "row_count": 1,
        "truncated": False,
        "index": {"capsule_count": 2, "engine": "test"},
    }
    if tree_scope is not None:
        result["tree_scope"] = tree_scope
    return result


@pytest.mark.parametrize("fmt", ["table", "csv"])
def test_incomplete_tree_scope_is_named_for_table_and_csv(
    monkeypatch: pytest.MonkeyPatch, capsule_dir: Path, views_dir: Path, fmt: str
) -> None:
    _save_grouped(views_dir)
    canned = _canned_result(
        {
            "scope": "tree",
            "capsules_selected": 2,
            "expansion_truncated": True,
            "complete": False,
            "incomplete_reasons": ["parent2: 2 of 3 children have arrived"],
        }
    )
    monkeypatch.setattr(view_cli, "run_query", lambda plan, base, **_: canned)

    result = _run(views_dir, capsule_dir, "--format", fmt)

    assert result.exit_code == 0, result.output
    assert "tree scope is incomplete" in result.stderr
    assert "parent2: 2 of 3 children have arrived" in result.stderr
    assert "capsule cap" in result.stderr
    assert "Warning" not in result.stdout


def test_complete_tree_scope_and_json_output_stay_silent(
    monkeypatch: pytest.MonkeyPatch, capsule_dir: Path, views_dir: Path
) -> None:
    _save_grouped(views_dir)
    complete = _canned_result(
        {
            "scope": "tree",
            "capsules_selected": 2,
            "expansion_truncated": False,
            "complete": True,
            "incomplete_reasons": [],
        }
    )
    monkeypatch.setattr(view_cli, "run_query", lambda plan, base, **_: complete)
    assert "Warning:" not in _run(views_dir, capsule_dir, "--format", "csv").stderr

    # JSON carries the flags itself, so it gets no extra warning.
    incomplete = _canned_result({"scope": "tree", "complete": False, "incomplete_reasons": []})
    monkeypatch.setattr(view_cli, "run_query", lambda plan, base, **_: incomplete)
    result = _run(views_dir, capsule_dir, "--json")
    assert result.exit_code == 0, result.output
    assert "Warning:" not in result.stderr
    assert json.loads(result.stdout)["tree_scope"]["complete"] is False


def test_incomplete_tree_without_reasons_still_warns() -> None:
    notes = view_cli._partial_result_notes(
        {"truncated": False, "tree_scope": {"complete": False}}
    )
    assert notes == ["tree scope is incomplete: no reason recorded"]
