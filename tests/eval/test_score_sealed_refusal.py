# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""A score is never added to a sealed capsule: it would sit outside the seal.

The one exception is the experiment runner, which scores the capsule its own
capture has just finalized (and, with NovaSeal configured, sealed).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import novafabric.trust.keyring as kr
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.cli.main import app
from novafabric.eval.annotation_queue import ItemState
from novafabric.eval.annotation_store import (
    ItemStateError,
    claim_next,
    create_queue,
    enqueue_item,
    get_item,
    submit_item,
)
from novafabric.eval.experiment import ExperimentTarget, TargetKind
from novafabric.eval.experiment_dataset import load_dataset
from novafabric.eval.experiment_runner import run_experiment
from novafabric.eval.score_config_catalog import register_config
from novafabric.eval.score_submission import CapsuleSealedError, submit
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    ScoreValueType,
    append_score,
    read_scores,
    write_scores,
)

runner = CliRunner()

_SPAN = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


@pytest.fixture(autouse=True)
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nfhome"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(kr, "_KEYRING_DIR", tmp_path / "keyring")


@pytest.fixture()
def capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "capsule"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n")
    (cap / "trace.jsonl").write_text(json.dumps({"span_digest": _SPAN}) + "\n")
    return cap


def _seal(capsule: Path) -> None:
    (capsule / ".seal").mkdir()


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        str(p.relative_to(root)): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
    }


def _score() -> Score:
    return Score(
        subject=_SPAN,
        name="m",
        value=True,
        value_type=ScoreValueType.BOOLEAN,
        source=ScoreSource.CODE,
        evaluator_id="t",
        eval_card_digest=_SPAN,
    )


def test_append_score_refuses_a_sealed_capsule_and_writes_nothing(capsule: Path) -> None:
    _seal(capsule)
    before = _tree(capsule)
    with pytest.raises(SealedCapsuleError, match="sealed"):
        append_score(capsule / SCORES_FILENAME, _score())
    assert _tree(capsule) == before


def test_write_scores_refuses_a_sealed_capsule_and_writes_nothing(capsule: Path) -> None:
    write_scores(capsule / SCORES_FILENAME, [_score()])
    _seal(capsule)
    before = _tree(capsule)
    with pytest.raises(SealedCapsuleError, match="sealed"):
        write_scores(capsule / SCORES_FILENAME, [_score(), _score()])
    assert _tree(capsule) == before


def test_append_score_on_an_unsealed_capsule_and_the_explicit_opt_out(capsule: Path) -> None:
    append_score(capsule / SCORES_FILENAME, _score())
    _seal(capsule)
    append_score(capsule / SCORES_FILENAME, _score(), allow_sealed=True)
    assert len(read_scores(capsule / SCORES_FILENAME)) == 2


def test_offline_emit_score_refuses_a_sealed_capsule(capsule: Path) -> None:
    _seal(capsule)
    before = _tree(capsule)
    check = [
        "eval", "offline", "--capsule", str(capsule), "--check", "coverage",
        "--declared-tools", "a",
    ]
    refused = runner.invoke(app, [*check, "--emit-score"])
    assert refused.exit_code == 2, refused.output
    assert "sealed" in refused.output
    assert _tree(capsule) == before
    # The check itself only reads, so it still runs without --emit-score.
    read_only = runner.invoke(app, check)
    assert read_only.exit_code == 0, read_only.output


@pytest.mark.parametrize("target", ["--capsule", "--scores-file"])
def test_score_add_refuses_a_sealed_capsule(tmp_path: Path, capsule: Path, target: str) -> None:
    card = tmp_path / "card.json"
    for args in (
        ["new", "--source", "code", "--card-id", "c", "--name", "C", "--out", str(card)],
        ["sign", str(card)],
        ["register", str(card)],
    ):
        done = runner.invoke(app, ["eval", "card", *args])
        assert done.exit_code == 0, done.output
    _seal(capsule)
    before = _tree(capsule)
    where = capsule if target == "--capsule" else capsule / SCORES_FILENAME
    refused = runner.invoke(
        app,
        ["eval", "score", "add", "--card", "c@0.1.0", "--subject", _SPAN, "--value", "0.5",
         target, str(where)],
    )
    assert refused.exit_code == 2, refused.output
    assert "sealed" in refused.output
    assert _tree(capsule) == before


def test_annotation_submit_refuses_a_sealed_capsule(tmp_path: Path, capsule: Path) -> None:
    db = tmp_path / "registry.db"
    register_config("factuality", ScoreValueType.BOOLEAN, "Correct?", db_path=db)
    create_queue("q1", ["factuality"], db_path=db)
    item = enqueue_item(
        "q1", subject=_SPAN, subject_kind="span", capsule_ref=str(capsule), db_path=db
    )
    claim_next("reviewer:a", db_path=db)
    _seal(capsule)
    before = _tree(capsule)
    with pytest.raises(ItemStateError, match="sealed"):
        submit_item(item.item_id, {"factuality": "true"}, db_path=db)
    assert _tree(capsule) == before
    assert get_item(item.item_id, db_path=db).state is ItemState.ASSIGNED


def test_submission_refuses_a_sealed_capsule_but_replays_a_stored_score(
    tmp_path: Path, capsule: Path
) -> None:
    kwargs: dict[str, Any] = {
        "name": "m",
        "value": 0.5,
        "value_type": "numeric",
        "evaluator_id": "ci://x",
        "subject": _SPAN,
        "source": "code",
        "eval_card_digest": _SPAN,
        "db_path": tmp_path / "registry.db",
    }
    stored = submit(capsule, **kwargs)
    _seal(capsule)
    before = _tree(capsule)
    with pytest.raises(CapsuleSealedError, match="sealed"):
        submit(capsule, **kwargs)
    # Re-submitting the stored record writes nothing, so it stays a no-op success.
    again = submit(capsule, score_id=stored.score.score_id, **kwargs)
    assert again.idempotent_replay is True
    assert _tree(capsule) == before

    cli = runner.invoke(
        app,
        ["score", "submit", "--capsule", str(capsule), "--name", "m", "--value", "0.5", "--value-type",
         "numeric", "--evaluator", "ci://x", "--subject", _SPAN, "--source", "code",
         "--eval-card", _SPAN],
    )
    assert cli.exit_code == 2, cli.output
    assert "sealed" in cli.output
    assert _tree(capsule) == before


def test_experiment_still_scores_a_capsule_its_capture_sealed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture.orchestrator import CaptureOrchestrator

    real_run = CaptureOrchestrator.run

    def sealing_run(self: CaptureOrchestrator, *args: Any, **kwargs: Any) -> Any:
        result = real_run(self, *args, **kwargs)
        _seal(result.capsule_dir)
        return result

    monkeypatch.setattr(CaptureOrchestrator, "run", sealing_run)
    data = tmp_path / "ds.jsonl"
    data.write_text(json.dumps({"item_id": "a", "input": "hi", "expected": "hi"}) + "\n")
    experiment = run_experiment(
        load_dataset(data),
        [sys.executable, "-c", "import sys; print(sys.argv[1])", "{input}"],
        target=ExperimentTarget(kind=TargetKind.AGENT, ref="stub-agent@1.0.0"),
        runs_dir=tmp_path / "runs",
    )
    scores = read_scores(Path(experiment.runs[0].capsule_ref) / SCORES_FILENAME)
    assert len(scores) == 1
