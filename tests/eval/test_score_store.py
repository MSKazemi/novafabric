"""Scores of a sealed capsule live outside it, and every reader still sees them.

The layout is asserted by hand (``$NOVAFABRIC_HOME/scores/<run_id>/<seal id>.jsonl``),
so a reader that looks anywhere else fails here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from _sealed_capsule import seal_home, tree, verifies
from assurance_challenge import corpus
from typer.testing import CliRunner

import novafabric.trust.keyring as kr
from novafabric.cli.main import app
from novafabric.eval.experiment import ItemRun, ItemRunStatus
from novafabric.eval.experiment_compare import ScoreEvidenceMissingError, _run_value
from novafabric.eval.inspect_interop import export_inspect_log
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    ScoreValueType,
    append_score,
)
from novafabric.query.cache import scan_capsule_dir_cached
from novafabric.query.indexer import scan_capsule_dir
from novafabric.retention.sweep import read_seal_root_digest
from novafabric.viewer.view import build_capsule_view

runner = CliRunner()

_SPAN = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
_CARD = "sha256:" + "1" * 64


@pytest.fixture(autouse=True)
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(kr, "_KEYRING_DIR", tmp_path / "keyring")
    seal_home(tmp_path / "nfhome", monkeypatch)


def _score(value: bool = True, *, source: ScoreSource = ScoreSource.CODE, **kw: object) -> Score:
    return Score(
        subject=_SPAN,
        name="m",
        value=value,
        value_type=ScoreValueType.BOOLEAN,
        source=source,
        evaluator_id="ci://x",
        eval_card_digest=_CARD,
        **kw,  # type: ignore[arg-type]
    )


def sealed_capsule(capsule: Path, extra: dict[str, str]) -> Path:
    """A sealed capsule with the ``created_at`` the query index needs."""
    manifest = {**corpus.manifest(), "created_at": "2026-01-01T00:00:00Z"}
    corpus.seal(capsule, corpus.write(capsule, {**corpus.files(), **extra}, manifest))
    return capsule


def _log_of(tmp_path: Path, capsule: Path) -> Path:
    run_id = yaml.safe_load((capsule / "capsule.yaml").read_text())["run_id"]
    seal = read_seal_root_digest(capsule)
    assert seal is not None
    return tmp_path / "nfhome" / "scores" / run_id / f"{seal.removeprefix('sha256:')}.jsonl"


def _stored(tmp_path: Path, *scores: Score) -> Path:
    """A sealed capsule under ``runs/`` whose only scores are in the store."""
    capsule = sealed_capsule(tmp_path / "runs" / "cap", {})
    for score in scores:
        append_score(_log_of(tmp_path, capsule), score)
    assert not (capsule / SCORES_FILENAME).exists()
    return capsule


def _rows(capsules: Path) -> list[float]:
    return [row.value for row in scan_capsule_dir(capsules).scores]


def test_the_query_index_reads_the_store(tmp_path: Path) -> None:
    capsule = _stored(tmp_path, _score())
    before = tree(capsule)
    assert _rows(capsule.parent) == [1.0]
    assert tree(capsule) == before
    assert verifies(capsule)


def test_a_cached_query_sees_a_score_stored_later(tmp_path: Path) -> None:
    capsule = _stored(tmp_path)
    cached = lambda: [r.value for r in scan_capsule_dir_cached(capsule.parent).scores]  # noqa: E731
    assert cached() == []
    append_score(_log_of(tmp_path, capsule), _score())  # the first: the file is new
    assert cached() == [1.0]
    append_score(_log_of(tmp_path, capsule), _score(False))  # an append to it
    assert sorted(cached()) == [0.0, 1.0]
    assert sorted(cached()) == [0.0, 1.0]  # and from the refreshed row


def test_another_seal_of_the_same_run_id_has_its_own_scores(tmp_path: Path) -> None:
    capsule = _stored(tmp_path, _score())
    other = sealed_capsule(tmp_path / "other" / "cap", {"trace.jsonl": "{}\n"})
    assert _log_of(tmp_path, other) != _log_of(tmp_path, capsule)
    assert _rows(other.parent) == []


def test_a_capsule_log_and_the_store_are_read_together(tmp_path: Path) -> None:
    sealed_in = _score(False)
    log = sealed_in.model_dump_json(exclude_none=True) + "\n"
    capsule = sealed_capsule(tmp_path / "runs" / "cap", {SCORES_FILENAME: log})
    append_score(_log_of(tmp_path, capsule), _score(True, supersedes=sealed_in.score_id))
    assert _rows(capsule.parent) == [1.0]  # the stored correction replaces it


def test_an_unsealed_capsule_keeps_its_own_log_only(tmp_path: Path) -> None:
    capsule = _stored(tmp_path, _score())
    for member in (capsule / ".seal").iterdir():
        member.unlink()
    (capsule / ".seal").rmdir()
    assert _rows(capsule.parent) == []


def test_scores_are_still_read_after_the_seal_is_removed(tmp_path: Path) -> None:
    capsule = _stored(tmp_path, _score())
    (capsule / ".seal").rename(capsule / ".seal.unsealed-20260101T000000Z")
    assert _rows(capsule.parent) == [1.0]


def test_the_html_view_shows_stored_scores(tmp_path: Path) -> None:
    capsule = _stored(tmp_path, _score())
    assert [s["suite"] for s in build_capsule_view(capsule).view["scores"]] == ["m"]


def test_experiment_compare_reads_the_store(tmp_path: Path) -> None:
    score = _score()
    capsule = _stored(tmp_path, score)
    run = ItemRun(
        item_id="a", capsule_ref=str(capsule), score_ids=[score.score_id],
        status=ItemRunStatus.OK,
    )
    assert _run_value(run, "m") == (1.0, ScoreValueType.BOOLEAN)
    _log_of(tmp_path, capsule).unlink()
    with pytest.raises(ScoreEvidenceMissingError, match="NOVAFABRIC_HOME"):
        _run_value(run, "m")


def test_eval_score_list(tmp_path: Path) -> None:
    score = _score()
    capsule = _stored(tmp_path, score)
    for target in (["--capsule", str(capsule)], ["--scores-file", str(capsule / SCORES_FILENAME)]):
        done = runner.invoke(app, ["eval", "score", "list", *target, "--json"])
        assert done.exit_code == 0, done.output
        assert [s["score_id"] for s in json.loads(done.stdout)] == [score.score_id], target


def test_diff_significance_reads_the_store(tmp_path: Path) -> None:
    from novafabric.cli.diff import _read_outcomes

    capsule = _stored(tmp_path, _score(), _score(False))
    assert _read_outcomes(capsule, "m") == [1, 0]
    assert _read_outcomes(capsule / SCORES_FILENAME, "m") == [1, 0]


def test_the_promote_gate_accepts_the_capsule_log_path(tmp_path: Path) -> None:
    from novafabric.cli.promote import _require_score_records

    capsule = _stored(tmp_path, _score())
    _require_score_records(capsule / SCORES_FILENAME, "m")  # no exit


def test_export_inspect(tmp_path: Path) -> None:
    capsule = _stored(tmp_path, _score(subject_kind="capsule"))
    assert '"m"' in json.dumps(export_inspect_log(capsule))


def test_inter_rater(tmp_path: Path) -> None:
    capsule = _stored(tmp_path, _score(source=ScoreSource.HUMAN))
    done = runner.invoke(app, ["eval", "inter-rater", "--capsule", str(capsule), "--json"])
    assert '"m"' in done.output, done.output
