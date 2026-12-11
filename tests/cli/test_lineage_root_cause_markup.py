"""`nova lineage root-cause` prints run ids, refs and signals literally.

A run id, node ref or error text comes from captured or imported data. Parsed as
Rich markup, ``[/]`` raised ``rich.errors.MarkupError`` (a traceback instead of the
report) and ``[bold]`` / ``[link=...]`` changed what the reader sees. Every such
value goes through ``novafabric.cli._markup.safe``.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge

runner = CliRunner()

_VICTIM = "v[/]x"
_CULPRIT = "b[/x]"
_ERROR = "boom [/] [bold]loud"


def _seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, failing: bool) -> None:
    db = tmp_path / "registry.db"
    target: dict[str, str] = {"kind": "run", "run_id": _CULPRIT}
    if failing:
        target.update(status="failed", error=_ERROR)
    LineageStore(db_path=db).insert_edge(
        LineageEdge(
            edge_type="consumed",
            source={"kind": "run", "run_id": _VICTIM, "status": "failed"},
            target=target,
            confidence="observed",
            capsule_run_id="cap-markup",
        )
    )
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))


def _clean_exit(result: object) -> bool:
    exc = getattr(result, "exception", None)
    return exc is None or isinstance(exc, SystemExit)


def test_markup_in_run_id_and_ref_prints_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(tmp_path, monkeypatch, failing=True)
    result = runner.invoke(app, ["lineage", "root-cause", _VICTIM])
    assert _clean_exit(result), result.exception
    assert result.exit_code == 0, result.output
    assert f"run:{_CULPRIT}" in result.output  # the "Most likely root cause" line
    assert _VICTIM in result.output  # the table title


def test_markup_in_error_signal_prints_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(tmp_path, monkeypatch, failing=True)
    result = runner.invoke(app, ["lineage", "root-cause", _VICTIM])
    assert _clean_exit(result), result.exception
    assert result.exit_code == 0, result.output
    # Rich wraps table cells only at spaces, so each token stays whole.
    assert "[bold]loud" in result.output
    assert "[/]" in result.output


def test_markup_in_ref_without_error_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(tmp_path, monkeypatch, failing=False)
    result = runner.invoke(app, ["lineage", "root-cause", _VICTIM])
    assert _clean_exit(result), result.exception
    assert result.exit_code == 0, result.output
    assert "no responsible node" in result.output
    assert _CULPRIT in result.output


def test_markup_in_unknown_run_id_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(tmp_path, monkeypatch, failing=True)
    result = runner.invoke(app, ["lineage", "root-cause", "n[/]o"])
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1
    assert "n[/]o" in result.output
