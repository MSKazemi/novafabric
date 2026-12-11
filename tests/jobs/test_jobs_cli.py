"""``nova jobs list|status`` and the read-only readers (ADR-0242 D6, experimental).

Pins: ``jobs.db`` is opened read-only and never created; no database is reported as
absent; an existing one that cannot be read fails (exit 1) and is never an empty
list; a list cut short says so; an unknown job is an error, not an empty answer.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app
from novafabric.jobs import JobState, JobStore
from novafabric.jobs.readonly import MAX_LIST_LIMIT, JobsDbUnreadable, read_job, read_jobs

runner = CliRunner()


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home" / "jobs.db"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(path))
    return path


def _seed(db: Path) -> dict[str, str]:
    """One succeeded replay, one failed replay, one queued export."""
    store = JobStore(db)
    ok = store.enqueue("replay", {"run_id": "r1", "mode": "forensic"})
    bad = store.enqueue("replay", {"run_id": "r2", "mode": "forensic"})
    queued = store.enqueue("export", {"what": "bundle"}, tenant_id="t2")
    claimed = store.claim_job(ok.job_id, "w1")
    assert claimed is not None
    store.finish(ok.job_id, "w1", {"verdict": "faithful"})
    claimed = store.claim_job(bad.job_id, "w1")
    assert claimed is not None
    store.fail(bad.job_id, "w1", "capsule not found")
    return {"succeeded": ok.job_id, "failed": bad.job_id, "queued": queued.job_id}


def _newest_first(db: Path) -> list[str]:
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute("SELECT job_id FROM jobs ORDER BY created_at DESC, job_id DESC")
        return [r[0] for r in rows.fetchall()]
    finally:
        conn.close()


def _invoke(*args: str) -> Result:
    return runner.invoke(app, ["jobs", *args])


# --------------------------------------------------------------------------- readers


class TestReaders:
    def test_list_newest_first(self, db: Path) -> None:
        _seed(db)
        jobs, truncated = read_jobs(db)
        assert [j.job_id for j in jobs] == _newest_first(db)
        assert truncated is False

    def test_filters(self, db: Path) -> None:
        ids = _seed(db)
        failed, _ = read_jobs(db, state=JobState.FAILED)
        assert [j.job_id for j in failed] == [ids["failed"]]
        replays, _ = read_jobs(db, kind="replay")
        assert {j.job_id for j in replays} == {ids["succeeded"], ids["failed"]}
        t2, _ = read_jobs(db, tenant_id="t2")
        assert [j.job_id for j in t2] == [ids["queued"]]
        none, _ = read_jobs(db, kind="export", state=JobState.FAILED)
        assert none == []

    def test_a_list_cut_short_says_so(self, db: Path) -> None:
        _seed(db)
        two, truncated = read_jobs(db, limit=2)
        assert len(two) == 2 and truncated is True
        three, truncated = read_jobs(db, limit=3)
        assert len(three) == 3 and truncated is False

    @pytest.mark.parametrize("limit", [0, MAX_LIST_LIMIT + 1])
    def test_a_limit_out_of_range_is_refused(self, db: Path, limit: int) -> None:
        _seed(db)
        with pytest.raises(ValueError, match="limit"):
            read_jobs(db, limit=limit)

    def test_read_one_job(self, db: Path) -> None:
        ids = _seed(db)
        job = read_job(db, ids["succeeded"])
        assert job is not None
        assert job.state is JobState.SUCCEEDED and job.result == {"verdict": "faithful"}
        assert read_job(db, "no-such-job") is None

    def test_never_creates_the_database(self, tmp_path: Path) -> None:
        path = tmp_path / "jobs.db"
        with pytest.raises(JobsDbUnreadable):
            read_jobs(path)
        assert not path.exists()

    def test_does_not_write_an_existing_database(self, db: Path) -> None:
        _seed(db)
        before = db.read_bytes()
        read_jobs(db)
        read_job(db, "anything")
        assert db.read_bytes() == before

    def test_reads_while_the_store_is_in_use(self, db: Path) -> None:
        store = JobStore(db)
        job = store.enqueue("replay", {"run_id": "r"})
        store.claim_job(job.job_id, "w1")
        jobs, _ = read_jobs(db)
        assert [j.state for j in jobs] == [JobState.RUNNING]

    def test_not_a_database_is_unreadable(self, tmp_path: Path) -> None:
        path = tmp_path / "jobs.db"
        path.write_bytes(b"not sqlite\n" * 64)
        with pytest.raises(JobsDbUnreadable, match="cannot read"):
            read_jobs(path)

    def test_no_jobs_table_is_unreadable(self, tmp_path: Path) -> None:
        path = tmp_path / "jobs.db"
        sqlite3.connect(path).close()
        with pytest.raises(JobsDbUnreadable, match="no such table"):
            read_jobs(path)

    @pytest.mark.parametrize(
        ("column", "value"),
        [("payload", "not json"), ("state", "exploded"), ("result", "{broken")],
    )
    def test_a_damaged_row_is_unreadable(self, db: Path, column: str, value: str) -> None:
        ids = _seed(db)
        conn = sqlite3.connect(db)
        with conn:
            conn.execute(f"UPDATE jobs SET {column} = ? WHERE job_id = ?",  # noqa: S608
                         (value, ids["succeeded"]))
        conn.close()
        with pytest.raises(JobsDbUnreadable, match="does not parse"):
            read_jobs(db)


# --------------------------------------------------------------------------- CLI


class TestListCli:
    def test_no_database_is_reported_and_not_created(self, db: Path) -> None:
        result = _invoke("list")
        assert result.exit_code == 0, result.output
        assert "No jobs database at" in result.output
        assert not db.exists()

    def test_no_database_as_json(self, db: Path) -> None:
        result = _invoke("list", "--json")
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc == {"store": "absent", "path": str(db), "count": 0,
                       "truncated": False, "jobs": []}
        assert not db.exists()

    def test_json_rows(self, db: Path) -> None:
        ids = _seed(db)
        result = _invoke("list", "--json")
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["store"] == "present" and doc["count"] == 3 and doc["truncated"] is False
        assert [j["job_id"] for j in doc["jobs"]] == _newest_first(db)
        failed = next(j for j in doc["jobs"] if j["job_id"] == ids["failed"])
        assert failed["state"] == "failed" and failed["error"] == "capsule not found"

    def test_state_and_kind_filters(self, db: Path) -> None:
        ids = _seed(db)
        result = _invoke("list", "--state", "failed", "--kind", "replay", "--json")
        assert result.exit_code == 0, result.output
        assert [j["job_id"] for j in json.loads(result.stdout)["jobs"]] == [ids["failed"]]

    def test_an_unknown_state_is_a_usage_error(self, db: Path) -> None:
        _seed(db)
        assert _invoke("list", "--state", "done").exit_code == 2

    @pytest.mark.parametrize("limit", ["0", str(MAX_LIST_LIMIT + 1)])
    def test_a_limit_out_of_range_is_a_usage_error(self, db: Path, limit: str) -> None:
        assert _invoke("list", "--limit", limit).exit_code == 2

    def test_table_output(self, db: Path) -> None:
        _seed(db)
        result = _invoke("list")
        assert result.exit_code == 0, result.output
        assert "No matching" not in result.output

    def test_no_match_is_said_plainly(self, db: Path) -> None:
        _seed(db)
        result = _invoke("list", "--state", "cancelled")
        assert result.exit_code == 0, result.output
        assert "No matching jobs" in result.output

    def test_a_cut_short_list_says_so(self, db: Path) -> None:
        _seed(db)
        result = _invoke("list", "--limit", "1")
        assert result.exit_code == 0, result.output
        assert "more jobs match" in result.output
        doc = json.loads(_invoke("list", "--limit", "1", "--json").stdout)
        assert doc["truncated"] is True and doc["count"] == 1

    def test_an_unreadable_database_fails_and_is_not_empty(self, db: Path) -> None:
        db.parent.mkdir(parents=True)
        db.write_bytes(b"not sqlite\n" * 64)
        result = _invoke("list", "--json")
        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)  # clean exit, not a traceback
        assert "cannot read" in result.output
        assert result.stdout.strip() == ""


class TestStatusCli:
    def test_status_json(self, db: Path) -> None:
        ids = _seed(db)
        result = _invoke("status", ids["succeeded"], "--json")
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["job_id"] == ids["succeeded"]
        assert doc["state"] == "succeeded" and doc["result"] == {"verdict": "faithful"}
        assert doc["payload"] == {"run_id": "r1", "mode": "forensic"}

    def test_status_text(self, db: Path) -> None:
        ids = _seed(db)
        result = _invoke("status", ids["failed"])
        assert result.exit_code == 0, result.output
        assert "state: failed" in result.output
        assert "error: capsule not found" in result.output

    def test_unknown_job_fails(self, db: Path) -> None:
        _seed(db)
        result = _invoke("status", "no-such-job")
        assert result.exit_code == 1
        assert "no job no-such-job" in result.output

    def test_no_database_fails_and_is_not_created(self, db: Path) -> None:
        result = _invoke("status", "anything")
        assert result.exit_code == 1
        assert "no jobs database" in result.output
        assert not db.exists()

    def test_markup_in_a_job_id_is_printed_literally(self, db: Path) -> None:
        _seed(db)
        result = _invoke("status", "[bold]x[/bold]")
        assert result.exit_code == 1
        assert "[bold]x[/bold]" in result.output
