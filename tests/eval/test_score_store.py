"""Scores of a sealed capsule live outside it, and every reader still sees them.

The layout is asserted by hand (``$NOVAFABRIC_HOME/scores/<run_id>/<seal id>.jsonl``),
so a reader that looks anywhere else fails here.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from _sealed_capsule import seal_home, tree, verifies
from assurance_challenge import corpus
from typer.testing import CliRunner

import novafabric.trust.keyring as kr
from novafabric.audit import AuditLog
from novafabric.backup.create import create_backup
from novafabric.backup.restore import restore_backup
from novafabric.cli.main import app
from novafabric.eval.experiment import ItemRun, ItemRunStatus
from novafabric.eval.experiment_compare import ScoreEvidenceMissingError, _run_value
from novafabric.eval.inspect_interop import export_inspect_log
from novafabric.eval.score_store import (
    ScoreKey,
    ScoreStore,
    ScoreStoreError,
    append_capsule_score,
    capsule_scores,
    score_store,
    stored_score_files,
)
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    ScoreValueType,
    append_score,
)
from novafabric.query.cache import scan_capsule_dir_cached
from novafabric.query.indexer import scan_capsule_dir
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import (
    Decision,
    PlannedDecision,
    RetentionAction,
    SweepItem,
    SweepOutcome,
)
from novafabric.retention.sweep import read_seal_root_digest
from novafabric.server.capsule_delete import DeleteFailedError, execute_delete, reap_tombstones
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


def test_the_files_of_a_capsules_stored_scores_are_named(tmp_path: Path) -> None:
    capsule = _stored(tmp_path, _score())
    home, names = stored_score_files(capsule)
    assert [home / name for name in names] == [_log_of(tmp_path, capsule)]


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


def test_eval_suite_chain_walks_the_stored_scores(tmp_path: Path) -> None:
    capsule = _stored(tmp_path, _score(), _score(False))
    document = Path(__file__).parents[1] / "fixtures" / "eval-suite-chain" / "valid"

    done = runner.invoke(
        app,
        ["eval", "suite-chain", "verify", str(document / "provenance.json"),
         "--capsule", str(capsule), "--json"],
    )

    assert json.loads(done.stdout)["scores_walked"] == 2, done.output


# ── Removing and backing up a capsule takes its stored scores ───────────────


def _scored_run(tmp_path: Path, name: str = "") -> tuple[Path, Path]:
    """``capsules/<run_id>`` (or ``capsules/<name>``), sealed, with one stored score."""
    run_id = str(corpus.manifest()["run_id"])
    capsule = sealed_capsule(tmp_path / "capsules" / (name or run_id), {})
    log = _log_of(tmp_path, capsule)
    append_score(log, _score())
    return capsule, log


def _other_seal_log(log: Path) -> Path:
    other = log.parent / f"{'0' * 64}.jsonl"
    append_score(other, _score())
    return other


def test_deleting_a_capsule_deletes_its_stored_scores(tmp_path: Path) -> None:
    capsule, log = _scored_run(tmp_path)
    other = _other_seal_log(log)
    execute_delete(capsule.parent, capsule.name, None)
    assert not capsule.exists()
    assert not log.exists()
    assert other.exists()  # scored under other sealed bytes


def test_deleting_a_copy_under_another_name_keeps_the_scores(tmp_path: Path) -> None:
    capsule, log = _scored_run(tmp_path, "copy")
    execute_delete(capsule.parent, capsule.name, None)
    assert not capsule.exists()
    assert log.exists()


def test_a_delete_that_is_rolled_back_keeps_the_scores(tmp_path: Path) -> None:
    capsule, log = _scored_run(tmp_path)
    conn = sqlite3.connect(":memory:")  # no runs-cache table: the index step fails
    with pytest.raises(DeleteFailedError):
        execute_delete(capsule.parent, capsule.name, conn)
    conn.close()
    assert capsule.exists()
    assert log.exists()


def test_reaping_a_crashed_delete_deletes_its_stored_scores(tmp_path: Path) -> None:
    capsule, log = _scored_run(tmp_path)
    tombs = capsule.parent.parent / ".deleting"
    tombs.mkdir()
    capsule.rename(tombs / f"{capsule.name}.1.abcd")
    assert reap_tombstones(capsule.parent, audit_path=tmp_path / "audit.jsonl") == 1
    assert not log.exists()


def test_a_retention_purge_deletes_the_stored_scores(tmp_path: Path) -> None:
    capsule, log = _scored_run(tmp_path)
    executor = SweepExecutor(
        registry="reg",
        principal="cron://x",
        audit_log=AuditLog(tmp_path / "audit.jsonl"),
        include_sealed=True,
    )
    item = SweepItem(
        item_id=capsule.name, created_at=datetime(2000, 1, 1, tzinfo=timezone.utc), path=capsule
    )
    decision = PlannedDecision(
        item=item,
        action=RetentionAction.PURGE,
        binding_id="b",
        matched_binding_ids=["b"],
        due_at=item.created_at,
        decision=Decision.DUE,
    )
    record = executor._apply_purge(decision)
    assert record.outcome is SweepOutcome.APPLIED
    assert not capsule.exists()
    assert not log.exists()


def test_a_backup_carries_the_stored_scores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    capsule, log = _scored_run(tmp_path)
    home = tmp_path / "nfhome"
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    result = create_backup(
        tmp_path / "set.tar.gz", home=home, audit_log_path=tmp_path / "no-audit.jsonl"
    )
    arc = log.relative_to(home).as_posix()
    assert arc in {m.path for m in result.manifest.members}
    restored = tmp_path / "restored"
    restore_backup(result.archive_path, home=restored)
    assert (restored / arc).read_bytes() == log.read_bytes()


# ── The store is addressed safely ───────────────────────────────────────────

_UNSAFE_RUN_IDS = ["../escape", "/abs/run", "a/b", "a\\b", "..", ".", "", "x" * 300]


def test_the_file_store_is_a_score_store() -> None:
    assert isinstance(score_store(), ScoreStore)


@pytest.mark.parametrize("run_id", _UNSAFE_RUN_IDS)
def test_a_key_takes_no_run_id_that_is_not_one_path_component(run_id: str) -> None:
    with pytest.raises(ValueError, match="run_id"):
        ScoreKey(run_id=run_id, seal_id="0" * 64)


@pytest.mark.parametrize("run_id", _UNSAFE_RUN_IDS)
def test_an_unsafe_run_id_in_a_capsule_writes_nothing(tmp_path: Path, run_id: str) -> None:
    capsule = tmp_path / "runs" / "cap"
    manifest = {**corpus.manifest(), "run_id": run_id}
    corpus.seal(capsule, corpus.write(capsule, corpus.files(), manifest))
    before = tree(tmp_path)
    with pytest.raises(ScoreStoreError):
        append_capsule_score(capsule, _score())
    assert tree(tmp_path) == before
    assert capsule_scores(capsule) == []


@pytest.mark.parametrize("linked", ["scores", "run"])
def test_a_linked_store_directory_is_never_followed(tmp_path: Path, linked: str) -> None:
    capsule, log = _scored_run(tmp_path)
    real = log.parent.parent if linked == "scores" else log.parent
    moved = tmp_path / "elsewhere"
    real.rename(moved)
    real.symlink_to(moved, target_is_directory=True)
    before = tree(moved)
    with pytest.raises(ValueError, match="symlink"):
        capsule_scores(capsule)
    with pytest.raises(ScoreStoreError, match="symlink"):
        append_capsule_score(capsule, _score())
    execute_delete(capsule.parent, capsule.name, None)
    assert tree(moved) == before
