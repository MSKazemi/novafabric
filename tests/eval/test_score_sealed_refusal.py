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

"""A sealed capsule is never changed by a score.

A writer given a capsule puts the score of a sealed one in the score store, so the
capsule's bytes stay as sealed. A writer given a file refuses when the seal covers
that file, and when a seal cannot be read every write is refused. A file writer
that is allowed to write shows in verification as added after sealing.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable

import pytest
from _sealed_capsule import nothing_added, seal_home, sealed_capsule, tree, verifies
from typer.testing import CliRunner

import novafabric.trust.keyring as kr
from novafabric._capsule_fs import CapsuleLinkError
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
from novafabric.eval.score_config_catalog import append_score_validated, register_config
from novafabric.eval.score_store import ScoreStoreError, capsule_scores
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
_TRACE = {"trace.jsonl": json.dumps({"span_id": "s1", "span_digest": _SPAN}) + "\n"}


@pytest.fixture(autouse=True)
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(kr, "_KEYRING_DIR", tmp_path / "keyring")
    seal_home(tmp_path / "nfhome", monkeypatch)


def _score() -> Score:
    return Score(
        subject=_SPAN,
        name="m",
        value=0.5,
        value_type=ScoreValueType.NUMERIC,
        source=ScoreSource.CODE,
        evaluator_id="ci://x",
        eval_card_digest=_SPAN,
    )


def _log_covered(tmp_path: Path) -> Path:
    """Sealed with a score log already in it: the seal lists scores.jsonl."""
    log = _score().model_dump_json(exclude_none=True) + "\n"
    return sealed_capsule(tmp_path / "covered", {**_TRACE, SCORES_FILENAME: log})


def _log_not_covered(tmp_path: Path) -> Path:
    """Sealed with no score log: writing one changes nothing the seal covers."""
    return sealed_capsule(tmp_path / "uncovered", dict(_TRACE))


def _added_after_sealing(capsule: Path) -> list[str]:
    """The files ``nova verify`` reports as not covered by the seal."""
    done = runner.invoke(app, ["verify", str(capsule), "--json"])
    unlisted: list[str] = json.loads(done.stdout)["not_covered_by_seal"]
    return unlisted


# ── the writer layer, called directly ────────────────────────────────────────

#: writer -> call with (score log, config database).
_WRITERS: dict[str, Callable[[Path, Path], object]] = {
    "append_score": lambda log, _db: append_score(log, _score()),
    "write_scores": lambda log, _db: write_scores(log, [_score()]),
    "append_score_validated": lambda log, db: append_score_validated(log, _score(), db_path=db),
}


@pytest.mark.parametrize("writer", _WRITERS)
def test_writers_refuse_a_covered_score_log_and_write_nothing(tmp_path: Path, writer: str) -> None:
    capsule = _log_covered(tmp_path)
    before = tree(capsule)
    with pytest.raises(SealedCapsuleError, match="sealed"):
        _WRITERS[writer](capsule / SCORES_FILENAME, tmp_path / "registry.db")
    assert tree(capsule) == before
    assert verifies(capsule)


@pytest.mark.parametrize("writer", _WRITERS)
def test_an_allowed_write_shows_as_added_after_sealing(tmp_path: Path, writer: str) -> None:
    capsule = _log_not_covered(tmp_path)
    assert _added_after_sealing(capsule) == []
    _WRITERS[writer](capsule / SCORES_FILENAME, tmp_path / "registry.db")
    assert _added_after_sealing(capsule) == [SCORES_FILENAME]
    assert verifies(capsule)


def test_writers_allow_a_score_log_the_seal_does_not_cover(tmp_path: Path) -> None:
    capsule = _log_not_covered(tmp_path)
    append_score(capsule / SCORES_FILENAME, _score())
    append_score(capsule / SCORES_FILENAME, _score())  # still not covered
    assert len(read_scores(capsule / SCORES_FILENAME)) == 2
    write_scores(capsule / SCORES_FILENAME, [_score()])
    assert len(read_scores(capsule / SCORES_FILENAME)) == 1
    assert verifies(capsule)


@pytest.mark.parametrize("seal", ["no-digest-list", "no-envelope", "garbage-envelope"])
def test_a_seal_that_cannot_say_what_it_covers_refuses(tmp_path: Path, seal: str) -> None:
    if seal == "no-digest-list":
        capsule = sealed_capsule(tmp_path / "old", dict(_TRACE), digests=False)
    else:
        capsule = tmp_path / "broken"
        (capsule / ".seal").mkdir(parents=True)
        if seal == "garbage-envelope":
            (capsule / ".seal" / "manifest.dsse").write_text("[1]")
    before = tree(capsule)
    with pytest.raises(SealedCapsuleError):
        append_score(capsule / SCORES_FILENAME, _score())
    assert tree(capsule) == before


# ── the surfaces ─────────────────────────────────────────────────────────────


def test_offline_emit_score(tmp_path: Path) -> None:
    def check(capsule: Path, *extra: str) -> Any:
        return runner.invoke(
            app,
            ["eval", "offline", "--capsule", str(capsule), "--check", "coverage",
             "--declared-tools", "a", *extra],
        )

    for capsule, already in ((_log_covered(tmp_path), 1), (_log_not_covered(tmp_path), 0)):
        before = tree(capsule)
        done = check(capsule, "--emit-score")
        assert done.exit_code == 0, done.output
        assert tree(capsule) == before
        assert verifies(capsule)
        assert len(capsule_scores(capsule)) == already + 1

    broken = _broken_seal(tmp_path)
    before = tree(broken)
    refused = check(broken, "--emit-score")
    assert refused.exit_code == 2, refused.output
    assert "verification" in refused.output
    assert tree(broken) == before


def _broken_seal(tmp_path: Path) -> Path:
    capsule = sealed_capsule(tmp_path / "broken-seal", dict(_TRACE))
    (capsule / ".seal" / "manifest.dsse").write_text("[1]")
    return capsule


def _register_card(tmp_path: Path) -> None:
    card = tmp_path / "card.json"
    for args in (
        ["new", "--source", "code", "--card-id", "c", "--name", "C", "--out", str(card)],
        ["sign", str(card)],
        ["register", str(card)],
    ):
        done = runner.invoke(app, ["eval", "card", *args])
        assert done.exit_code == 0, done.output


def _add(target: list[str]) -> Any:
    args = ["eval", "score", "add", "--card", "c@0.1.0", "--subject", _SPAN, "--value", "0.5"]
    return runner.invoke(app, [*args, *target])


@pytest.mark.parametrize("target", ["--capsule", "--scores-file"])
def test_score_add(tmp_path: Path, target: str) -> None:
    _register_card(tmp_path)

    def add(capsule: Path) -> Any:
        where = capsule if target == "--capsule" else capsule / SCORES_FILENAME
        return _add([target, str(where)])

    for capsule, already in ((_log_covered(tmp_path), 1), (_log_not_covered(tmp_path), 0)):
        before = tree(capsule)
        done = add(capsule)
        assert done.exit_code == 0, done.output
        assert tree(capsule) == before
        assert len(capsule_scores(capsule)) == already + 1

    broken = _broken_seal(tmp_path)
    before = tree(broken)
    refused = add(broken)
    assert refused.exit_code == 2, refused.output
    assert "verification" in refused.output
    assert tree(broken) == before


def test_annotation_submit(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    register_config("factuality", ScoreValueType.BOOLEAN, "Correct?", db_path=db)
    create_queue("q1", ["factuality"], db_path=db)

    def claimed(capsule: Path) -> str:
        item = enqueue_item(
            "q1", subject=_SPAN, subject_kind="span", capsule_ref=str(capsule), db_path=db
        )
        claim_next("reviewer:a", db_path=db)
        return item.item_id

    broken = _broken_seal(tmp_path)
    before = tree(broken)
    item_id = claimed(broken)
    with pytest.raises(ItemStateError, match="seal verification failed"):
        submit_item(item_id, {"factuality": "true"}, db_path=db)
    assert tree(broken) == before
    assert get_item(item_id, db_path=db).state is ItemState.ASSIGNED

    covered = _log_covered(tmp_path)
    before = tree(covered)
    item, _ = submit_item(claimed(covered), {"factuality": "true"}, db_path=db)
    assert item.state is ItemState.COMPLETED
    assert tree(covered) == before
    assert len(capsule_scores(covered)) == 2


def test_submission(tmp_path: Path) -> None:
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
    covered = _log_covered(tmp_path)
    sealed_in = read_scores(covered / SCORES_FILENAME)[0]
    before = tree(covered)
    # Re-submitting the record sealed into the capsule writes nothing.
    assert submit(covered, score_id=sealed_in.score_id, **kwargs).idempotent_replay is True
    first = submit(covered, **kwargs)
    assert first.idempotent_replay is False
    assert submit(covered, score_id=first.score.score_id, **kwargs).idempotent_replay is True
    # A correction of a stored record finds it in the store.
    fixed = submit(covered, supersedes=first.score.score_id, **kwargs)
    assert fixed.idempotent_replay is False
    cli = runner.invoke(
        app,
        ["score", "submit", "--capsule", str(covered), "--name", "m", "--value", "0.5",
         "--value-type", "numeric", "--evaluator", "ci://x", "--subject", _SPAN,
         "--source", "code", "--eval-card", _SPAN],
    )
    assert cli.exit_code == 0, cli.output
    assert len(capsule_scores(covered)) == 4
    assert tree(covered) == before
    assert verifies(covered)

    broken = _broken_seal(tmp_path)
    before = tree(broken)
    with pytest.raises(CapsuleSealedError, match="seal verification failed"):
        submit(broken, **kwargs)
    assert tree(broken) == before


# ── a path anywhere inside the capsule ───────────────────────────────────────

_NESTED = "payloads/out.jsonl"


def _nested_covered(tmp_path: Path) -> Path:
    """Sealed with a file in a subdirectory, which the seal lists."""
    log = _score().model_dump_json(exclude_none=True) + "\n"
    return sealed_capsule(tmp_path / "nested", {**_TRACE, _NESTED: log})


@pytest.mark.parametrize("write", ["append", "rewrite"])
@pytest.mark.parametrize(
    "spelling", ["plain", "dotdot", "missing-dotdot", "linked-dir", "linked-capsule", "relative"]
)
def test_writers_refuse_a_covered_file_however_the_path_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str, write: str
) -> None:
    capsule = _nested_covered(tmp_path)
    (tmp_path / "to-payloads").symlink_to(capsule / "payloads")
    (tmp_path / "to-capsule").symlink_to(capsule)
    if spelling == "relative":
        monkeypatch.chdir(capsule / "payloads")
    path = {
        "plain": capsule / _NESTED,
        "dotdot": capsule / "payloads" / ".." / _NESTED,
        # The check runs before the writer creates the missing directory.
        "missing-dotdot": capsule / "new" / ".." / _NESTED,
        "linked-dir": tmp_path / "to-payloads" / "out.jsonl",
        "linked-capsule": tmp_path / "to-capsule" / _NESTED,
        "relative": Path("out.jsonl"),
    }[spelling]
    before = tree(capsule)
    with pytest.raises(SealedCapsuleError, match="sealed"):
        if write == "append":
            append_score(path, _score())
        else:
            write_scores(path, [_score()])
    assert tree(capsule) == before
    assert verifies(capsule)


@pytest.mark.parametrize("rel", ["capsule.yaml", ".seal/manifest.dsse", ".seal/new.jsonl"])
def test_writers_refuse_the_manifest_and_the_seal_itself(tmp_path: Path, rel: str) -> None:
    capsule = _log_not_covered(tmp_path)
    before = tree(capsule)
    with pytest.raises(SealedCapsuleError):
        append_score(capsule / rel, _score())
    assert tree(capsule) == before
    assert verifies(capsule)


def test_a_link_at_the_file_name_does_not_reach_a_covered_file(tmp_path: Path) -> None:
    capsule = _nested_covered(tmp_path)
    link = tmp_path / "scores.jsonl"
    link.symlink_to(capsule / _NESTED)
    before = tree(capsule)
    with pytest.raises(CapsuleLinkError):
        append_score(link, _score())
    write_scores(link, [_score()])  # replaces the link, never writes through it
    assert not link.is_symlink()
    assert tree(capsule) == before
    assert verifies(capsule)


def test_a_new_file_in_a_subdirectory_of_a_sealed_capsule_is_allowed(tmp_path: Path) -> None:
    capsule = _nested_covered(tmp_path)
    append_score(capsule / "payloads" / "later.jsonl", _score())
    append_score(capsule / "extra" / "later.jsonl", _score())
    assert sorted(_added_after_sealing(capsule)) == ["extra/later.jsonl", "payloads/later.jsonl"]
    assert verifies(capsule)


def test_score_add_scores_file_in_a_subdirectory(tmp_path: Path) -> None:
    _register_card(tmp_path)
    capsule = _nested_covered(tmp_path)
    before = tree(capsule)
    refused = _add(["--scores-file", str(capsule / _NESTED)])
    assert refused.exit_code == 2, refused.output
    assert "sealed" in refused.output
    assert tree(capsule) == before
    assert verifies(capsule)


@pytest.mark.parametrize(
    "option, rel",
    [
        ("--scores-file", "other.jsonl"),
        ("--scores-file", "extra/scores.jsonl"),
        ("--capsule", "extra"),
    ],
)
def test_score_add_adds_nothing_to_a_sealed_capsule(
    tmp_path: Path, option: str, rel: str
) -> None:
    _register_card(tmp_path)
    capsule = _log_not_covered(tmp_path)
    (tmp_path / "to-capsule").symlink_to(capsule)
    before = tree(capsule)
    for root in (capsule, tmp_path / "to-capsule"):
        refused = _add([option, str(root / rel)])
        assert refused.exit_code == 2, refused.output
        assert "sealed" in refused.output
        assert tree(capsule) == before
    assert nothing_added(capsule)


def test_score_add_writes_a_scores_file_outside_every_capsule(tmp_path: Path) -> None:
    _register_card(tmp_path)
    log = tmp_path / "elsewhere" / "scores.jsonl"
    done = _add(["--scores-file", str(log)])
    assert done.exit_code == 0, done.output
    assert len(read_scores(log)) == 1


# ── experiment run ───────────────────────────────────────────────────────────


def _experiment(tmp_path: Path) -> Any:
    data = tmp_path / "ds.jsonl"
    data.write_text(json.dumps({"item_id": "a", "input": "hi", "expected": "hi"}) + "\n")
    return run_experiment(
        load_dataset(data),
        [sys.executable, "-c", "import sys; print(sys.argv[1])", "{input}"],
        target=ExperimentTarget(kind=TargetKind.AGENT, ref="stub-agent@1.0.0"),
        runs_dir=tmp_path / "runs",
    )


def test_experiment_scores_the_capsule_its_capture_sealed(tmp_path: Path) -> None:
    run = _experiment(tmp_path).runs[0]
    capsule = Path(run.capsule_ref)
    assert (capsule / ".seal").is_dir()
    assert not (capsule / SCORES_FILENAME).exists()
    assert [s.score_id for s in capsule_scores(capsule)] == run.score_ids
    report = runner.invoke(app, ["verify", str(capsule), "--strict", "--json"])
    verdict = json.loads(report.stdout)
    assert verdict["not_covered_by_seal"] == [], report.output
    assert "files-not-covered" not in verdict["unanchored_claims"]


def test_experiment_item_is_an_error_when_its_score_has_no_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object) -> None:
        raise ScoreStoreError("sealed")

    monkeypatch.setattr("novafabric.eval.experiment_runner.append_capsule_score", refuse)
    run = _experiment(tmp_path).runs[0]
    assert run.status.value == "error"
    assert run.score_ids == []
