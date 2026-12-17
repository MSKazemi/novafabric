"""JobStore semantics (ADR-0242 D1/D2): the claim is the lock, the lease is
recovery, terminal writes are worker-guarded."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from novafabric.jobs import Job, JobNotFoundError, JobState, JobStore, StaleWorkerError


@pytest.fixture()
def store(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "jobs.db")


def test_enqueue_get_roundtrip(store: JobStore) -> None:
    job = store.enqueue("demo", {"x": 1}, tenant_id="t1", max_attempts=2)
    got = store.get(job.job_id)
    assert got.state is JobState.QUEUED
    assert got.payload == {"x": 1}
    assert got.tenant_id == "t1"
    assert got.max_attempts == 2
    assert got.attempt == 0


def test_get_unknown_raises(store: JobStore) -> None:
    with pytest.raises(JobNotFoundError):
        store.get("nope")


def test_enqueue_validates(store: JobStore) -> None:
    with pytest.raises(ValueError):
        store.enqueue("  ")
    with pytest.raises(ValueError):
        store.enqueue("demo", max_attempts=0)


def test_claim_is_fifo_and_kind_filtered(store: JobStore) -> None:
    a = store.enqueue("alpha")
    store.enqueue("beta")
    claimed = store.claim("w1", kinds=("alpha",))
    assert claimed is not None and claimed.job_id == a.job_id
    assert claimed.state is JobState.RUNNING
    assert claimed.attempt == 1
    assert store.claim("w1", kinds=("alpha",)) is None  # no more alphas


def test_two_workers_cannot_claim_the_same_job(store: JobStore) -> None:
    """The xdist-race lesson: the claim must be atomic, not check-then-act."""
    for _ in range(5):
        store.enqueue("demo")
    claims: list[Job] = []
    lock = threading.Lock()

    def worker(wid: str) -> None:
        while True:
            job = store.claim(wid)
            if job is None:
                return
            with lock:
                claims.append(job)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ids = [j.job_id for j in claims]
    assert len(ids) == 5
    assert len(set(ids)) == 5, "a job was claimed twice"


def test_finish_requires_the_claiming_worker(store: JobStore) -> None:
    job = store.enqueue("demo")
    claimed = store.claim("w1")
    assert claimed is not None
    with pytest.raises(StaleWorkerError):
        store.finish(job.job_id, "impostor", {})
    done = store.finish(job.job_id, "w1", {"ok": True})
    assert done.state is JobState.SUCCEEDED
    assert done.result == {"ok": True}
    assert done.finished_at is not None


@pytest.mark.parametrize("bad", [["a"], "done", 3, True])
def test_finish_refuses_a_non_mapping_result_and_keeps_listing_readable(
    store: JobStore, bad: object
) -> None:
    job = store.enqueue("demo")
    assert store.claim("w1") is not None
    with pytest.raises(TypeError, match="must be a mapping"):
        store.finish(job.job_id, "w1", bad)  # type: ignore[arg-type]
    # Nothing was written: the job is still running and every read still works.
    assert store.get(job.job_id).state is JobState.RUNNING
    assert [j.job_id for j in store.list_jobs()] == [job.job_id]
    assert store.finish(job.job_id, "w1", None).state is JobState.SUCCEEDED


def test_cancel_running_drops_late_result(store: JobStore) -> None:
    job = store.enqueue("demo")
    store.claim("w1")
    cancelled = store.cancel(job.job_id)
    assert cancelled.state is JobState.CANCELLED
    with pytest.raises(StaleWorkerError):
        store.finish(job.job_id, "w1", {"late": True})
    assert store.get(job.job_id).state is JobState.CANCELLED


def test_lease_expiry_requeues_then_fails(store: JobStore) -> None:
    job = store.enqueue("demo", max_attempts=2)

    store.claim("w1", lease_seconds=-1.0)  # already expired
    recovered = store.expire_leases()
    assert [j.job_id for j in recovered] == [job.job_id]
    assert store.get(job.job_id).state is JobState.QUEUED

    store.claim("w2", lease_seconds=-1.0)  # second (final) attempt, expired
    recovered = store.expire_leases()
    got = store.get(job.job_id)
    assert got.state is JobState.FAILED
    assert got.error is not None and "lease expired" in got.error


def test_lease_expiry_error_is_exact_when_no_attempt_failed_before(store: JobStore) -> None:
    job = store.enqueue("demo", max_attempts=1)
    store.claim("w1", lease_seconds=-1.0)
    store.expire_leases()
    got = store.get(job.job_id)
    assert got.state is JobState.FAILED
    assert got.error == (
        "lease expired after 1 attempt(s) — worker died or process restarted"
    )


def test_lease_expiry_on_the_last_attempt_is_not_masked_by_an_earlier_error(
    store: JobStore,
) -> None:
    # Attempt 1: the handler raised; the error is recorded and the job requeued
    # (what JobRunner does). Attempt 2 (the last): the worker died. The job's
    # error used to stay "boom on attempt 1" (COALESCE kept it), so the final
    # failure was blamed on the handler and the lease expiry never showed.
    job = store.enqueue("demo", max_attempts=2)
    store.claim("w1")
    store.fail(job.job_id, "w1", "boom on attempt 1")
    assert store.requeue_failed(job.job_id).state is JobState.QUEUED
    store.claim("w2", lease_seconds=-1.0)

    recovered = store.expire_leases()

    assert [j.job_id for j in recovered] == [job.job_id]
    got = store.get(job.job_id)
    assert got.state is JobState.FAILED
    assert got.attempt == 2
    assert got.error is not None
    assert got.error.startswith("lease expired after 2 attempt(s)"), got.error
    assert got.error.endswith("; an earlier attempt failed: boom on attempt 1"), got.error


def test_requeued_lease_expiry_keeps_the_earlier_error_untouched(store: JobStore) -> None:
    # A lease expiry with attempts left requeues and does not rewrite the error.
    job = store.enqueue("demo", max_attempts=3)
    store.claim("w1")
    store.fail(job.job_id, "w1", "boom on attempt 1")
    store.requeue_failed(job.job_id)
    store.claim("w2", lease_seconds=-1.0)  # attempt 2 of 3
    store.expire_leases()
    got = store.get(job.job_id)
    assert got.state is JobState.QUEUED
    assert got.error == "boom on attempt 1"


def test_heartbeat_extends_only_for_holder(store: JobStore) -> None:
    job = store.enqueue("demo")
    store.claim("w1", lease_seconds=5.0)
    assert store.heartbeat(job.job_id, "w1", lease_seconds=60.0) is True
    assert store.heartbeat(job.job_id, "other") is False
    got = store.get(job.job_id)
    assert got.lease_expires_at is not None


def test_requeue_failed_is_bounded_and_respects_cancel(store: JobStore) -> None:
    job = store.enqueue("demo", max_attempts=2)
    store.claim("w1")
    store.fail(job.job_id, "w1", "boom")
    assert store.requeue_failed(job.job_id).state is JobState.QUEUED

    store.claim("w1")  # attempt 2 == max_attempts
    store.fail(job.job_id, "w1", "boom again")
    assert store.requeue_failed(job.job_id).state is JobState.FAILED  # refused


def test_list_jobs_filters(store: JobStore) -> None:
    store.enqueue("a", tenant_id="t1")
    store.enqueue("b", tenant_id="t2")
    store.enqueue("a", tenant_id="t1")
    assert len(store.list_jobs(tenant_id="t1")) == 2
    assert len(store.list_jobs(kind="b")) == 1
    assert len(store.list_jobs(state=JobState.QUEUED)) == 3


# --- review misc-3-03 / server-07: claim a specific job ---------------------------


def test_claim_job_claims_exactly_the_named_job(store: JobStore) -> None:
    orphan = store.enqueue("replay")  # left queued by a crashed request
    mine = store.enqueue("replay")
    claimed = store.claim_job(mine.job_id, "w1", lease_seconds=60)
    assert claimed is not None and claimed.job_id == mine.job_id
    assert claimed.state is JobState.RUNNING
    assert store.get(orphan.job_id).state is JobState.QUEUED  # untouched


def test_claim_job_refuses_a_job_that_is_not_queued(store: JobStore) -> None:
    job = store.enqueue("replay")
    assert store.claim_job(job.job_id, "w1") is not None
    assert store.claim_job(job.job_id, "w2") is None  # already running
    assert store.claim_job("no-such-job", "w1") is None


def test_retry_returns_a_running_job_to_the_queue_in_one_write(store: JobStore) -> None:
    job = store.enqueue("demo", max_attempts=2)
    store.claim("w1")
    got = store.retry(job.job_id, "w1", "boom")
    assert got.state is JobState.QUEUED
    assert got.error == "boom"
    assert got.attempt == 1
    assert got.worker_id is None
    assert got.finished_at is None
    assert store.claim("w2") is not None


@pytest.mark.parametrize("why", ["another worker", "cancelled", "finished", "no attempt left"])
def test_retry_is_refused_and_changes_nothing(store: JobStore, why: str) -> None:
    job = store.enqueue("demo", max_attempts=1 if why == "no attempt left" else 2)
    store.claim("w1")
    if why == "cancelled":
        store.cancel(job.job_id)
    if why == "finished":
        store.finish(job.job_id, "w1", {"ok": True})
    before = store.get(job.job_id)
    with pytest.raises(StaleWorkerError):
        store.retry(job.job_id, "w2" if why == "another worker" else "w1", "boom")
    assert store.get(job.job_id) == before
