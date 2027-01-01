"""A stored value in a CLI table is printed, not read as Rich markup.

A table cell is markup like any printed string: ``[/]`` raised ``MarkupError``
and ``[bold]`` vanished from the row.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app

#: Crashes when read as markup; short enough not to wrap.
TEXT = "[/]x[b]"


@pytest.fixture(autouse=True)
def _wide(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "250")


def _run(*args: str) -> Result:
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result


def test_eval_score_list(tmp_path: Path) -> None:
    from novafabric.eval.scores import Score, ScoreSource, ScoreValueType

    score = Score(
        subject="sha256:" + "a" * 64,
        name=TEXT,
        value="[/]v",
        value_type=ScoreValueType.CATEGORICAL,
        source=ScoreSource.HUMAN,
        evaluator_id="me",
        eval_card_digest="sha256:" + "b" * 64,
    )
    scores = tmp_path / "scores.jsonl"
    scores.write_text(score.model_dump_json(exclude_none=True) + "\n")

    said = _run("eval", "score", "list", "--scores-file", str(scores)).output

    assert TEXT in said and "[/]v" in said


def test_euaiact_export_pretty(tmp_path: Path) -> None:
    capsule = tmp_path / "capsules" / "r1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        json.dumps({"run_id": TEXT, "status": "[/]s", "created_at": "2026-01-01T00:00:00Z"})
    )

    said = _run("euaiact", "export", "--capsules-dir", str(tmp_path / "capsules"), "--pretty")

    assert TEXT in said.output and "[/]s" in said.output


def test_eval_list_keeps_an_entry_point_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    from importlib.metadata import EntryPoint

    from novafabric.cli import eval_run

    broken = EntryPoint(name="gone", value="no_such_module:Suite [extra]", group="g")
    monkeypatch.setattr(eval_run, "entry_points", lambda group: [broken])

    said = _run("eval", "list").output

    assert "no_such_module:Suite [extra]" in said


def test_experiment_list(tmp_path: Path) -> None:
    from novafabric.eval.experiment import (
        DatasetRef,
        Experiment,
        ExperimentTarget,
        TargetKind,
        save_experiment,
    )

    digest = "sha256:" + "a" * 64
    experiment = Experiment(
        dataset_ref=DatasetRef(name=TEXT, version="1", dataset_hash=digest, split_hash=digest),
        target=ExperimentTarget(kind=TargetKind.PROMPT, ref="[/]t"),
        runs=[],
        aggregate=[],
        status="running",
    )
    save_experiment(experiment, tmp_path)

    said = _run("experiment", "list", "--experiments-dir", str(tmp_path)).output

    assert f"{TEXT}@1" in said and "[/]t" in said
