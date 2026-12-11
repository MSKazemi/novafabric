"""JobRunner behavior (ADR-0242 D3/D4): bounded pool, handler contract,
bounded retries, cooperative cancel, clean stop."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from novafabric.jobs import Job, JobHandler, JobRunner, JobState, JobStore

# Timing-sensitive (poller cadence + thread pool under xdist load): keep the
# module on one worker so CPU starvation cannot stretch the margins.
pytestmark = pytest.mark.xdist_group("jobs-runner")


@pytest.fixture()
def store(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "jobs.db")


def _wait_for(predicate, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


def test_handler_must_declare_idempotency() -> None:
    with pytest.raises(ValueError, match="already_done"):
        JobHandler(kind="k", fn=lambda job: None)
    JobHandler(kind="k", fn=lambda job: None, idempotent=True)  # ok
    JobHandler(kind="k", fn=lambda job: None, already_done=lambda job: False)  # ok


def test_runner_executes_and_records_result(store: JobStore) -> None:
    def handler(job: Job) -> dict:
        return {"doubled": job.payload["n"] * 2}

    runner = JobRunner(
        store,
        [JobHandler(kind="double", fn=handler, idempotent=True)],
        workers=2,
        poll_interval=0.05,
    )
    job = store.enqueue("double", {"n": 21})
    runner.start()
    try:
        _wait_for(lambda: store.get(job.job_id).state is JobState.SUCCEEDED)
    finally:
        runner.stop()
    got = store.get(job.job_id)
    assert got.result == {"doubled": 42}


def test_already_done_guard_short_circuits(store: JobStore) -> None:
    calls: list[str] = []

    runner = JobRunner(
        store,
        [
            JobHandler(
                kind="guarded",
                fn=lambda job: calls.append(job.job_id),  # type: ignore[arg-type,return-value]
                already_done=lambda job: True,
            )
        ],
        poll_interval=0.05,
    )
    job = store.enqueue("guarded")
    runner.start()
    try:
        _wait_for(lambda: store.get(job.job_id).state is JobState.SUCCEEDED)
    finally:
        runner.stop()
    assert calls == []
    assert store.get(job.job_id).result == {"already_done": True}


def test_failures_retry_bounded_then_fail(store: JobStore) -> None:
    attempts: list[int] = []

    def flaky(job: Job) -> dict:
        attempts.append(job.attempt)
        raise RuntimeError(f"boom on attempt {job.attempt}")

    runner = JobRunner(
        store,
        [JobHandler(kind="flaky", fn=flaky, idempotent=True)],
        poll_interval=0.05,
    )
    job = store.enqueue("flaky", max_attempts=3)
    runner.start()
    try:
        _wait_for(lambda: store.get(job.job_id).state is JobState.FAILED)
        # No further attempts after terminal failure.
        time.sleep(0.2)
    finally:
        runner.stop()
    got = store.get(job.job_id)
    # The assertion is UNCHANGED and deliberately still strict -- widening it
    # would delete the evidence. Only the failure *message* is enriched.
    #
    # Known flake, seen three times in a real gate (2026-09-03, 2026-09-10 x2),
    # always as `[1, 2] != [1, 2, 3]`: the job reached FAILED having run the
    # handler twice with max_attempts=3. Two candidate mechanisms, neither
    # confirmed, and the `error` column is what discriminates them:
    #
    #   "lease expired after N attempt(s)" -> an attempt was CLAIMED (which
    #       increments `attempt`) but starved before the handler ran, and
    #       expire_leases() failed the job on a budget that was never spent.
    #       That is a real reliability defect in the jobs subsystem.
    #   "boom on attempt 3"               -> a pure test race; the state was
    #       read before the third attempt's bookkeeping landed.
    #
    # Two prior attempts to reproduce on demand (40 in-process iterations and
    # 12 pytest runs, both under 20 CPU burners) produced 0 failures, so the
    # column has never been read. It is printed here so the NEXT occurrence in
    # any gate is decisive rather than another sighting.
    assert attempts == [1, 2, 3], (
        f"attempts={attempts} state={got.state} error={got.error!r} "
        f"max_attempts=3 -- see .claude/plans/known-flake-jobs-retry-2026-09-03.md; "
        f"an 'error' naming a lease expiry means the retry budget was charged "
        f"for an attempt that never ran"
    )
    assert got.error is not None and "boom on attempt 3" in got.error


def test_cancel_requested_drops_late_result(store: JobStore) -> None:
    release = threading.Event()

    def slow(job: Job) -> dict:
        release.wait(10.0)
        return {"finished": True}

    runner = JobRunner(
        store,
        [JobHandler(kind="slow", fn=slow, idempotent=True)],
        poll_interval=0.05,
    )
    job = store.enqueue("slow")
    runner.start()
    try:
        _wait_for(lambda: store.get(job.job_id).state is JobState.RUNNING)
        store.cancel(job.job_id)
        release.set()
        time.sleep(0.3)  # let the handler's late finish be refused
    finally:
        runner.stop()
    got = store.get(job.job_id)
    assert got.state is JobState.CANCELLED
    assert got.result is None, "a cancelled job must not gain a late result"


def test_stop_drains_and_double_start_refused(store: JobStore) -> None:
    runner = JobRunner(
        store, [JobHandler(kind="x", fn=lambda j: None, idempotent=True)]
    )
    runner.start()
    with pytest.raises(RuntimeError):
        runner.start()
    runner.stop()
    runner.start()  # restartable after stop
    runner.stop()


def test_a_runner_with_no_handlers_is_refused(store: JobStore) -> None:
    # review misc-3-12: kinds=() meant "claim any kind", so the runner claimed a job
    # it had no handler for, then leaked it as running forever.
    with pytest.raises(ValueError, match="at least one handler"):
        JobRunner(store, [])


def test_a_job_of_an_unknown_kind_is_failed_not_leaked(store: JobStore) -> None:
    runner = JobRunner(
        store, [JobHandler(kind="known", fn=lambda job: {}, idempotent=True)], workers=1
    )
    stray = store.enqueue("mystery", {}, max_attempts=1)
    claimed = store.claim(runner.worker_id, kinds=("mystery",), lease_seconds=30)
    assert claimed is not None and claimed.job_id == stray.job_id
    runner._inflight.add(claimed.job_id)
    runner._run_one(claimed)
    assert claimed.job_id not in runner._inflight
    got = store.get(stray.job_id)
    assert got.state is JobState.FAILED
    assert "no handler" in (got.error or "")


def test_the_runner_never_claims_a_kind_it_has_no_handler_for(store: JobStore) -> None:
    runner = JobRunner(
        store, [JobHandler(kind="known", fn=lambda job: {}, idempotent=True)],
        workers=1, poll_interval=0.05,
    )
    other = store.enqueue("other", {})
    runner.start()
    try:
        time.sleep(0.4)
    finally:
        runner.stop()
    assert store.get(other.job_id).state is JobState.QUEUED


def test_stop_keeps_the_lease_alive_while_jobs_drain(store: JobStore) -> None:
    """A draining runner still holds its jobs: another runner sharing the
    database must not see their leases expire and run them a second time."""
    started = threading.Event()
    release = threading.Event()

    def handler(job: Job) -> dict:
        started.set()
        assert release.wait(timeout=30.0)
        return {"ok": True}

    runner = JobRunner(
        store,
        [JobHandler(kind="slow", fn=handler, idempotent=True)],
        workers=1,
        poll_interval=0.05,
        lease_seconds=0.5,
    )
    job = store.enqueue("slow")
    runner.start()
    assert started.wait(timeout=30.0)
    stopper = threading.Thread(target=runner.stop)
    stopper.start()
    try:
        time.sleep(1.5)  # three lease lengths into the drain
        assert store.expire_leases() == []
    finally:
        release.set()
        stopper.join(timeout=30.0)
    got = store.get(job.job_id)
    assert got.state is JobState.SUCCEEDED
    assert got.attempt == 1


def test_restarted_runner_claims_and_runs(store: JobStore) -> None:
    runner = JobRunner(
        store,
        [JobHandler(kind="k", fn=lambda job: {"ok": True}, idempotent=True)],
        poll_interval=0.05,
    )
    runner.start()
    runner.stop()
    runner.start()
    try:
        job = store.enqueue("k")
        _wait_for(
            lambda: store.get(job.job_id).state is JobState.SUCCEEDED, timeout=10.0
        )
    finally:
        runner.stop()


def test_claim_outliving_stop_is_not_held_by_a_restarted_runner(
    store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A poller stuck in ``claim`` past the join timeout comes back to a runner
    with no pool; the job it claimed must not be heartbeated forever."""
    claiming = threading.Event()
    resume = threading.Event()
    real_claim = store.claim

    def slow_claim(*args: object, **kwargs: object) -> Job | None:
        claiming.set()
        assert resume.wait(timeout=30.0)
        return real_claim(*args, **kwargs)  # type: ignore[arg-type]

    runner = JobRunner(
        store,
        [JobHandler(kind="k", fn=lambda job: None, idempotent=True)],
        workers=1,
        poll_interval=0.05,
        lease_seconds=0.5,
    )
    job = store.enqueue("k", max_attempts=2)
    monkeypatch.setattr(store, "claim", slow_claim)
    runner.start()
    poller = runner._loop_thread
    assert poller is not None and claiming.wait(timeout=30.0)
    runner.stop(timeout=0.05)
    resume.set()
    poller.join(timeout=30.0)
    monkeypatch.setattr(store, "claim", real_claim)
    runner.start()
    try:
        # The abandoned lease expires and the job runs on its second attempt.
        _wait_for(
            lambda: store.get(job.job_id).state is JobState.SUCCEEDED, timeout=10.0
        )
    finally:
        runner.stop()
