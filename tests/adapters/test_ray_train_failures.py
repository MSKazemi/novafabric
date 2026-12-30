"""Failed, killed, stopped and restarted Ray Train workers never read as a complete run.

The first part uses a stand-in for ``ray.train``; the live part needs ``ray[train]`` (2.61).
"""
from __future__ import annotations

import os
import pickle
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.adapters import ray_train
from novafabric.adapters.ray_train import (
    EXTENSION_KEY,
    capture_train_worker,
    record_checkpoint,
    record_restored_checkpoint,
    record_tune_trial,
)
from novafabric.evidence import ray_train_workers
from novafabric.evidence.ray_train_workers import RayTrainRunReport, aggregate_train_workers


def _capsules(store: Path) -> list[Path]:
    """Every directory a run left, the unfinished ones of killed workers included."""
    return [path for path in store.iterdir() if path.is_dir()]


def _report(store: Path, expected: int | None = 2) -> RayTrainRunReport:
    return aggregate_train_workers(_capsules(store), expected_workers=expected)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., None]:
    """Run one captured worker of a run in ``tmp_path / "store"``."""

    def run(
        rank: int, body: Callable[[], object] = lambda: None, *, size: int = 2, name: str = "exp"
    ) -> None:
        module = ModuleType("ray.train")
        module.get_context = lambda: SimpleNamespace(  # type: ignore[attr-defined]
            get_world_rank=lambda: rank, get_world_size=lambda: size,
            get_experiment_name=lambda: name,
        )
        monkeypatch.setitem(sys.modules, "ray", ModuleType("ray"))
        monkeypatch.setitem(sys.modules, "ray.train", module)
        capture_train_worker("train", data_dir=tmp_path / "store")(lambda: body())()

    return run


def _raise(error: BaseException) -> Callable[[], None]:
    def body() -> None:
        raise error

    return body


def test_a_run_is_complete_only_when_every_expected_worker_succeeded(
    worker: Callable[..., None], tmp_path: Path
) -> None:
    store = tmp_path / "store"
    worker(1)
    alone = _report(store, None)  # the worker itself says that there were two
    assert (alone.completeness, alone.missing_ranks) == ("partial", [0])
    worker(0)
    report = _report(store)
    assert report.completeness == "complete"
    assert [w.world_rank for w in report.workers] == [0, 1]
    assert _report(store, None).completeness == "unknown"
    three = _report(store, 3)
    assert (three.completeness, three.missing_ranks) == ("partial", [2])
    assert _report(store, 1).completeness == "partial"
    again = aggregate_train_workers(_capsules(store) * 2, expected_workers=2)
    assert (again.completeness, again.duplicate_deliveries) == ("complete", 2)


def test_a_failed_worker_beside_one_that_succeeded(
    worker: Callable[..., None], tmp_path: Path
) -> None:
    worker(0)
    with pytest.raises(RuntimeError, match="boom"):
        worker(1, _raise(RuntimeError("boom")))
    report = _report(tmp_path / "store")
    assert report.completeness == "partial" and report.missing_ranks == []
    (failed,) = (w for w in report.workers if w.status != "success")
    assert (failed.status, failed.world_rank) == ("failure", 1)
    assert report.not_successful == [failed.run_id]


@pytest.mark.parametrize("stop", [KeyboardInterrupt(), SystemExit(0)])
def test_training_that_was_stopped_half_way(
    worker: Callable[..., None], tmp_path: Path, stop: BaseException
) -> None:
    weights = tmp_path / "step-1.pt"
    weights.write_bytes(b"1")

    def half() -> None:
        record_checkpoint(weights)
        raise stop

    worker(0)
    with pytest.raises(type(stop)):
        worker(1, half)
    report = _report(tmp_path / "store")
    assert report.completeness == "partial"
    (stopped,) = report.not_successful
    manifest = yaml.safe_load((tmp_path / "store" / stopped / "capsule.yaml").read_text())
    assert manifest["status"] == "partial"
    # What it had saved until then is still there.
    (entry,) = manifest["extensions"][EXTENSION_KEY]["checkpoints"]
    assert entry["digest_source"] == "verified"


def test_a_worker_process_that_was_killed(worker: Callable[..., None], tmp_path: Path) -> None:
    worker(0)
    code = (
        "import os, sys\n"
        "from novafabric.adapters.ray_train import capture_train_worker\n"
        "capture_train_worker('train', data_dir=sys.argv[1])(lambda: os._exit(7))()\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "store")],
        capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 7, done.stderr
    report = _report(tmp_path / "store")
    assert report.completeness == "partial"
    assert [r.reason for r in report.rejected] == ["incomplete_capture"]
    assert report.missing_ranks == [1]
    # Nobody has to say how many workers there were for a killed one to show.
    assert _report(tmp_path / "store", None).completeness == "partial"


def test_a_worker_whose_capture_could_not_start_is_missing(
    worker: Callable[..., None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker(0)

    def broken(**_kwargs: Any) -> None:
        raise OSError("no store")

    monkeypatch.setattr(ray_train, "begin_capture", broken)
    worker(1)  # training goes on
    report = _report(tmp_path / "store")
    assert (report.completeness, report.missing_ranks) == ("partial", [1])


def test_halves_of_two_attempts_do_not_make_a_whole_run(
    worker: Callable[..., None], tmp_path: Path
) -> None:
    worker(0)
    with pytest.raises(RuntimeError):
        worker(1, _raise(RuntimeError("boom")))
    worker(0)
    worker(1)
    report = _report(tmp_path / "store")
    assert report.completeness == "partial"
    assert report.repeated_ranks == [0, 1] and len(report.not_successful) == 1


def test_a_lost_worker_cannot_be_seen_so_the_report_says_lower_bound(
    worker: Callable[..., None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A limit, not a goal: nothing of the first execution is left, so it cannot be named."""
    begin = ray_train.begin_capture

    def broken(**_kwargs: Any) -> None:
        raise OSError("no store")

    monkeypatch.setattr(ray_train, "begin_capture", broken)
    with pytest.raises(RuntimeError):
        worker(0, _raise(RuntimeError("boom")), size=1)
    monkeypatch.setattr(ray_train, "begin_capture", begin)
    worker(0, size=1)  # the restart
    report = _report(tmp_path / "store", 1)
    assert (report.completeness, report.attempts_observed) == ("complete", "lower_bound")


@pytest.mark.parametrize("other", [{"name": "another"}, {"size": 3}])
def test_workers_of_two_runs_are_not_one(
    worker: Callable[..., None], tmp_path: Path, other: dict[str, Any]
) -> None:
    worker(0)
    worker(1, **other)
    assert _report(tmp_path / "store").completeness == "partial"


def test_what_is_not_a_worker_capsule_is_rejected(
    worker: Callable[..., None], tmp_path: Path
) -> None:
    store = tmp_path / "store"
    worker(0)
    worker(1)
    manifest = _capsules(store)[0] / "capsule.yaml"
    text = yaml.safe_load(manifest.read_text())
    del text["extensions"]
    manifest.write_text(yaml.safe_dump(text))
    report = _report(store)
    assert report.completeness == "partial"
    assert [r.reason for r in report.rejected] == ["not_a_train_worker"]


def test_one_capsule_with_two_contents_is_a_conflict(
    worker: Callable[..., None], tmp_path: Path
) -> None:
    store = tmp_path / "store"
    worker(0)
    worker(1)
    copy = tmp_path / "copy"
    shutil.copytree(_capsules(store)[0], copy)
    (copy / "env.lock").write_text("changed: true\n")
    report = aggregate_train_workers([*_capsules(store), copy], expected_workers=2)
    assert report.completeness == "partial"
    assert len(report.conflicts) == 1 and len(report.missing_ranks) == 1


def test_a_worker_capsule_that_was_only_partly_copied(
    worker: Callable[..., None], tmp_path: Path
) -> None:
    store = tmp_path / "store"
    worker(0)
    worker(1)
    (_capsules(store)[0] / "trace.jsonl").unlink()
    report = _report(store)
    assert report.completeness == "partial"
    assert [r.reason for r in report.rejected] == ["damaged_copy"]
    assert len(report.missing_ranks) == 1


@pytest.mark.parametrize("expected", [0, -1, True, 2.0])
def test_a_number_of_workers_that_is_none_is_refused(expected: Any) -> None:
    with pytest.raises(ValueError, match="expected_workers"):
        aggregate_train_workers([], expected_workers=expected)


def test_the_extension_key_matches_the_adapter() -> None:
    assert ray_train_workers.EXTENSION_KEY == EXTENSION_KEY


def test_a_checkpoint_that_comes_back_is_read_again(tmp_path: Path) -> None:
    """Gone, back with the same bytes, back with others: each entry says what was there."""
    checkpoint = tmp_path / "ckpt"

    def save(data: bytes) -> None:
        checkpoint.mkdir()
        (checkpoint / "model.pt").write_bytes(data)

    entries: list[dict[str, Any] | None] = []

    @capture_train_worker("train", data_dir=tmp_path / "store")
    def loop() -> None:
        save(b"one")
        entries.append(record_checkpoint(checkpoint, ref="s3://b/latest"))
        known = (entries[0] or {})["digest"]
        shutil.rmtree(checkpoint)
        entries.append(record_checkpoint(checkpoint, ref="s3://b/latest", digest=known))
        save(b"one")
        entries.append(record_checkpoint(checkpoint, ref="s3://b/latest", digest=known))
        shutil.rmtree(checkpoint)
        save(b"two")
        entries.append(record_checkpoint(checkpoint, ref="s3://b/latest", digest=known))

    loop()
    (path,) = (tmp_path / "store").glob("*/capsule.yaml")
    facet = yaml.safe_load(path.read_text())["extensions"][EXTENSION_KEY]
    assert facet["checkpoints"] == entries
    first, gone, same, other = facet["checkpoints"]
    assert gone["digest_source"] == "self_reported" and gone["not_verified_reason"] == "unreadable"
    assert same["digest_source"] == other["digest_source"] == "verified"
    assert same["digest"] == first["digest"] and "self_reported_digest" not in same
    assert other["digest"] != first["digest"]
    assert other["self_reported_digest"] == first["digest"]


def test_a_captured_loop_can_be_sent_to_a_worker(tmp_path: Path) -> None:
    """Ray pickles a loop that a worker cannot import by value: its globals travel with it."""
    loop: Any = capture_train_worker("train", data_dir=tmp_path)(lambda: None)
    names = [name for name in loop.__code__.co_names if name in loop.__globals__]
    assert names
    for name in names:
        pickle.dumps(loop.__globals__[name])
    for cell in loop.__closure__:
        if cell.cell_contents is not loop.__wrapped__:
            pickle.dumps(cell.cell_contents)


# ── live Ray ─────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def fit() -> Iterator[Callable[..., Any]]:
    """Run a loop on two real workers: ``fit(loop, storage, max_failures=0)``."""
    os.environ.setdefault("RAY_USAGE_STATS_ENABLED", "0")
    ray = pytest.importorskip("ray")
    pytest.importorskip("ray.train", exc_type=ImportError)
    from ray.train.v2.api.data_parallel_trainer import DataParallelTrainer

    def run(loop: Callable[[], None], storage: Path, max_failures: int = 0) -> Any:
        return DataParallelTrainer(
            loop,
            scaling_config=ray.train.ScalingConfig(num_workers=2),
            run_config=ray.train.RunConfig(
                name="exp", storage_path=str(storage),
                failure_config=ray.train.FailureConfig(max_failures=max_failures),
            ),
        ).fit()

    ray.init(num_cpus=2, include_dashboard=False)
    try:
        yield run
    finally:
        ray.shutdown()


def test_live_each_tune_trial_is_a_run_of_its_own(tmp_path: Path) -> None:
    """A Tune trial that starts a Train run names itself to the workers in the loop config.

    It starts its own Ray, so it stays above the first test that uses ``fit``.
    """
    ray = pytest.importorskip("ray")
    pytest.importorskip("ray.tune", exc_type=ImportError)
    pytest.importorskip("ray.train", exc_type=ImportError)
    from ray.train.v2.api.data_parallel_trainer import DataParallelTrainer

    store, runs = tmp_path / "store", str(tmp_path / "ray")

    @capture_train_worker("train", data_dir=store)
    def loop(config: dict[str, str]) -> None:
        record_tune_trial(config["trial_id"])

    def trainable(config: dict[str, int]) -> None:
        import ray.train
        import ray.tune

        trial_id = ray.tune.get_context().get_trial_id()
        DataParallelTrainer(
            loop,
            train_loop_config={"trial_id": trial_id},
            scaling_config=ray.train.ScalingConfig(num_workers=2),
            run_config=ray.train.RunConfig(name=f"train-{trial_id}", storage_path=runs),
        ).fit()
        ray.tune.report({"done": 1})

    ray.init(num_cpus=4, include_dashboard=False)
    try:
        sweep = ray.tune.Tuner(
            trainable,
            param_space={"x": ray.tune.grid_search([1, 2])},
            run_config=ray.tune.RunConfig(name="sweep", storage_path=runs),
        ).fit()
        assert not sweep.errors, sweep.errors
    finally:
        ray.shutdown()

    by_trial: dict[str, list[Path]] = {}
    for capsule in _capsules(store):
        facet = yaml.safe_load((capsule / "capsule.yaml").read_text())["extensions"][EXTENSION_KEY]
        by_trial.setdefault(facet["tune_trial"]["trial_id"], []).append(capsule)
    assert len(by_trial) == 2
    for trial_id, capsules in by_trial.items():
        report = aggregate_train_workers(capsules, expected_workers=2)
        assert report.completeness == "complete", report
        assert report.tune_trial_ids == [trial_id]
        assert report.experiment_names == [f"train-{trial_id}"]
    everything = aggregate_train_workers(_capsules(store), expected_workers=2)
    assert everything.completeness == "partial"
    assert everything.tune_trial_ids == sorted(by_trial)


def test_live_two_workers_make_a_complete_run(fit: Callable[..., Any], tmp_path: Path) -> None:
    store = tmp_path / "store"

    @capture_train_worker("train", data_dir=store)
    def loop() -> None:
        return None

    fit(loop, tmp_path / "ray")
    report = _report(store)
    assert report.completeness == "complete", report
    assert [(w.world_rank, w.world_size) for w in report.workers] == [(0, 2), (1, 2)]
    assert report.experiment_names == ["exp"]


@pytest.mark.parametrize("how", ["raise", "kill"])
def test_live_a_failed_worker_makes_the_run_partial(
    fit: Callable[..., Any], tmp_path: Path, how: str
) -> None:
    import ray.train

    store = tmp_path / "store"

    @capture_train_worker("train", data_dir=store)
    def loop() -> None:
        import ray.train

        if ray.train.get_context().get_world_rank() == 1:
            if how == "kill":
                os._exit(1)
            raise RuntimeError("boom")

    with pytest.raises(ray.train.TrainingFailedError):
        fit(loop, tmp_path / "ray")
    # Ray may stop the other worker before it is done, so nothing is said about that one.
    report = _report(store)
    assert report.completeness == "partial"
    ended = {w.world_rank: w.status for w in report.workers}
    if how == "raise":
        assert ended[1] == "failure"
    else:
        assert 1 in report.missing_ranks
        assert "incomplete_capture" in [r.reason for r in report.rejected]


def test_live_a_restarted_run_gets_its_checkpoint_back(
    fit: Callable[..., Any], tmp_path: Path
) -> None:
    store = tmp_path / "store"

    @capture_train_worker("train", data_dir=store)
    def loop() -> None:
        import ray.train

        saved = ray.train.get_checkpoint()
        if saved is not None:
            with saved.as_directory() as folder:
                record_checkpoint(folder, ref="restored")
            return
        rank = ray.train.get_context().get_world_rank()
        with tempfile.TemporaryDirectory() as folder:
            if rank == 0:
                Path(folder, "model.pt").write_bytes(b"weights")
                ray.train.report({}, checkpoint=ray.train.Checkpoint.from_directory(folder))
            else:
                ray.train.report({})
        # Returns when the checkpoint is one that a restarted worker gets.
        ray.train.get_all_reported_checkpoints(
            consistency_mode=ray.train.CheckpointConsistencyMode.COMMITTED
        )
        if rank == 1:
            raise RuntimeError("boom")

    fit(loop, tmp_path / "ray", max_failures=1)

    written = tmp_path / "written"
    written.mkdir()
    (written / "model.pt").write_bytes(b"weights")
    entries: list[Any] = []

    @capture_train_worker("expected", data_dir=tmp_path / "other")
    def expected() -> None:
        entries.append(record_checkpoint(written))

    expected()

    facets = [
        yaml.safe_load(path.read_text())["extensions"][EXTENSION_KEY]
        for path in store.glob("*/capsule.yaml")
    ]
    restored = {
        f["worker"]["world_rank"]: entry["digest"]
        for f in facets for entry in f["checkpoints"] if entry["ref"] == "restored"
    }
    assert restored == {0: entries[0]["digest"], 1: entries[0]["digest"]}
    # The run recovered, and a worker of it did fail.
    report = _report(store)
    assert report.completeness == "partial"
    assert 1 in report.repeated_ranks and report.not_successful


def test_live_a_restarted_run_is_linked_to_the_attempt_it_resumed(
    fit: Callable[..., Any], tmp_path: Path
) -> None:
    store = tmp_path / "store"

    @capture_train_worker("train", data_dir=store)
    def loop() -> None:
        import time

        import ray.train

        saved = ray.train.get_checkpoint()
        if saved is not None:
            with saved.as_directory() as folder:
                record_restored_checkpoint(folder)
            return
        rank = ray.train.get_context().get_world_rank()
        with tempfile.TemporaryDirectory() as folder:
            if rank == 0:
                Path(folder, "model.pt").write_bytes(b"weights")
                record_checkpoint(folder)
                ray.train.report({}, checkpoint=ray.train.Checkpoint.from_directory(folder))
            else:
                ray.train.report({})
        ray.train.get_all_reported_checkpoints(
            consistency_mode=ray.train.CheckpointConsistencyMode.COMMITTED
        )
        if rank == 1:
            time.sleep(5)  # rank 0 has returned and written its capsule by now
            raise RuntimeError("boom")

    fit(loop, tmp_path / "ray", max_failures=1)

    report = _report(store)
    workers = {w.run_id: w for w in report.workers}
    assert report.completeness == "partial", report
    assert report.unlinked_restores == []
    assert [workers[link.from_run_id].world_rank for link in report.restored_from] == [0, 0]
    assert sorted(workers[link.run_id].world_rank for link in report.restored_from) == [0, 1]
    assert {link.digest_source for link in report.restored_from} == {"verified"}
