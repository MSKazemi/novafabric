"""``nova jobs cancel`` (ADR-0242 D6, experimental).

Pins: queued and running jobs are cancelled through the store's guarded cancel; a
finished job is refused and left as it was; an already cancelled job is a no-op;
it asks unless --yes; it never creates the database and never writes a file that
is not a readable job store (JobStore would add its schema to it); a job that
finishes between the check and the cancel is reported, not claimed cancelled.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

import novafabric.cli.background_jobs as background_jobs
from novafabric.cli.main import app
from novafabric.jobs import Job, JobState, JobStore

runner = CliRunner()


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home" / "jobs.db"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(path))
    return path


def _cancel(*args: str, stdin: str | None = None) -> Result:
    return runner.invoke(app, ["jobs", "cancel", *args], input=stdin)


def _queued(db: Path) -> str:
    return JobStore(db).enqueue("replay", {"run_id": "r1"}).job_id


def _running(db: Path) -> str:
    store = JobStore(db)
    job_id = store.enqueue("replay", {"run_id": "r2"}).job_id
    assert store.claim_job(job_id, "w1") is not None
    return job_id


def _state(db: Path, job_id: str) -> JobState:
    return JobStore(db).get(job_id).state


def _assert_clean_failure(result: Result) -> None:
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)  # a clean exit, not a traceback


# --------------------------------------------------------------------------- cancels


def test_a_queued_job_is_cancelled(db: Path) -> None:
    job_id = _queued(db)
    result = _cancel(job_id, "--yes")
    assert result.exit_code == 0, result.output
    assert "It will not start" in result.output
    job = JobStore(db).get(job_id)
    assert job.state is JobState.CANCELLED and job.cancel_requested is True


def test_a_running_job_is_cancelled_and_the_message_says_the_worker_is_not_signalled(
    db: Path,
) -> None:
    job_id = _running(db)
    result = _cancel(job_id, "--yes")
    assert result.exit_code == 0, result.output
    assert "worker was not signalled" in " ".join(result.output.split())
    assert _state(db, job_id) is JobState.CANCELLED


def test_json_outcome(db: Path) -> None:
    job_id = _queued(db)
    result = _cancel(job_id, "--yes", "--json")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["outcome"] == "cancelled"
    assert doc["job"]["job_id"] == job_id and doc["job"]["state"] == "cancelled"


def test_an_already_cancelled_job_is_a_no_op(db: Path) -> None:
    job_id = _queued(db)
    JobStore(db).cancel(job_id)
    before = JobStore(db).get(job_id)
    result = _cancel(job_id, "--yes", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["outcome"] == "already_cancelled"
    assert JobStore(db).get(job_id) == before


# --------------------------------------------------------------------------- refusals


@pytest.mark.parametrize("finish", ["succeeded", "failed"])
def test_a_finished_job_is_refused_and_left_alone(db: Path, finish: str) -> None:
    job_id = _running(db)
    store = JobStore(db)
    if finish == "succeeded":
        store.finish(job_id, "w1", {"ok": True})
    else:
        store.fail(job_id, "w1", "boom")
    before = store.get(job_id)
    result = _cancel(job_id, "--yes")
    _assert_clean_failure(result)
    assert f"already {finish}" in result.output
    assert store.get(job_id) == before


def test_a_refusal_in_json_is_on_stdout_with_exit_1(db: Path) -> None:
    job_id = _running(db)
    JobStore(db).finish(job_id, "w1", None)
    result = _cancel(job_id, "--yes", "--json")
    _assert_clean_failure(result)
    assert json.loads(result.stdout)["outcome"] == "refused"


def test_it_asks_and_no_leaves_the_job_alone(db: Path) -> None:
    job_id = _queued(db)
    result = _cancel(job_id, stdin="n\n")
    _assert_clean_failure(result)
    assert "answer was no" in result.output
    assert _state(db, job_id) is JobState.QUEUED


def test_it_asks_and_yes_cancels(db: Path) -> None:
    job_id = _queued(db)
    result = _cancel(job_id, stdin="y\n")
    assert result.exit_code == 0, result.output
    assert _state(db, job_id) is JobState.CANCELLED


def test_an_unknown_job_fails(db: Path) -> None:
    _queued(db)
    result = _cancel("no-such-job", "--yes")
    _assert_clean_failure(result)
    assert "no job no-such-job" in result.output


def test_no_database_fails_and_is_not_created(db: Path) -> None:
    result = _cancel("anything", "--yes")
    _assert_clean_failure(result)
    assert "no jobs database" in result.output
    assert not db.exists()


def test_a_file_that_is_not_sqlite_is_refused_and_not_written(db: Path) -> None:
    db.parent.mkdir(parents=True)
    db.write_bytes(b"not sqlite\n" * 64)
    result = _cancel("anything", "--yes")
    _assert_clean_failure(result)
    assert "cannot read" in result.output
    assert db.read_bytes() == b"not sqlite\n" * 64


def test_a_database_without_a_jobs_table_gets_no_schema(db: Path) -> None:
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("CREATE TABLE other (x INTEGER)")
    conn.close()
    result = _cancel("anything", "--yes")
    _assert_clean_failure(result)
    conn = sqlite3.connect(db)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert tables == {"other"}


def test_a_job_that_finishes_in_between_is_not_claimed_cancelled(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = _running(db)
    stale: Job = JobStore(db).get(job_id)
    JobStore(db).finish(job_id, "w1", {"ok": True})
    monkeypatch.setattr(background_jobs, "read_job", lambda _db, _id: stale)
    result = _cancel(job_id, "--yes")
    _assert_clean_failure(result)
    assert "before it could be cancelled" in result.output
    assert _state(db, job_id) is JobState.SUCCEEDED


def test_markup_in_a_job_id_is_printed_literally(db: Path) -> None:
    _queued(db)
    result = _cancel("[bold]x[/bold]", "--yes")
    _assert_clean_failure(result)
    assert "[bold]x[/bold]" in result.output
