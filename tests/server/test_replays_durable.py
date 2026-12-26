"""Replay jobs survive the process (ADR-0242 slice 1, first consumer).

The pre-ADR ``_JOBS`` dict lost every job on restart (GET → 404, work silently
gone) and was invisible to sibling ``--workers`` processes. These tests pin
the new durable behavior: state readable across "restarts" (fresh store over
the same file), interrupted work visible as ``failed`` — never silent — and
the public response vocabulary unchanged.
"""

from __future__ import annotations

import queue
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.jobs import JobState, JobStore  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.routes import replays  # noqa: E402


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    capsules = tmp_path / "capsules"
    capsules.mkdir()
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsules))
    cfg = ServerConfig(
        insecure_no_auth=True,
        db_path=str(tmp_path / "registry.db"),
    )
    app = create_app(cfg)
    with TestClient(app) as c:
        yield c


def _make_capsule(capsule_dir: Path, run_id: str) -> None:
    d = capsule_dir / run_id
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_text("schema_version: '0.2'\nrun_id: " + run_id + "\n")


def test_schedule_reports_and_persists(client: TestClient, tmp_path: Path) -> None:
    _make_capsule(tmp_path / "capsules", "run-1")
    resp = client.post("/v0/replays", json={"run_id": "run-1", "mode": "dry_run"})
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["run_id"] == "run-1"
    assert body["mode"] == "dry_run"
    assert body["status"] in {"pending", "running", "completed", "failed"}
    replay_id = body["replay_id"]

    # The job is durable: visible directly in the store file, not a dict.
    store = JobStore(tmp_path / "jobs.db")
    job = store.get(replay_id)
    assert job.kind == "replay"
    assert job.payload["run_id"] == "run-1"

    # And the API reads it back (poll to terminal to avoid leaking a thread).
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        status = client.get(f"/v0/replays/{replay_id}").json()["status"]
        if status in {"completed", "failed"}:
            break
        time.sleep(0.05)
    assert status in {"completed", "failed"}


def test_interrupted_job_is_visible_failed_not_silent(tmp_path: Path, client: TestClient) -> None:
    """Simulated crash: a running single-attempt job whose lease expired reads
    ``failed`` with an explicit interruption error after 'restart' recovery."""
    store = JobStore(tmp_path / "jobs.db")
    job = store.enqueue(
        "replay", {"run_id": "run-x", "mode": "dry_run"}, max_attempts=1
    )
    claimed = store.claim("dead-worker", kinds=("replay",), lease_seconds=-1.0)
    assert claimed is not None and claimed.job_id == job.job_id

    # "Restart": recovery sweep (the route runs this on first store touch).
    JobStore(tmp_path / "jobs.db").expire_leases()

    got = store.get(job.job_id)
    assert got.state is JobState.FAILED
    assert got.error is not None and "worker died or process restarted" in got.error

    resp = client.get(f"/v0/replays/{job.job_id}")
    assert resp.status_code == 200
    assert resp.json()["status"] == "failed"


def test_cancel_semantics_unchanged(client: TestClient, tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.db")
    job = store.enqueue("replay", {"run_id": "r", "mode": "dry_run"}, max_attempts=1)

    resp = client.delete(f"/v0/replays/{job.job_id}")
    assert resp.status_code == 200
    assert resp.json()["status"] == "cancelled"

    # Terminal-state cancel conflicts, as before.
    resp = client.delete(f"/v0/replays/{job.job_id}")
    assert resp.status_code == 409


def test_unknown_replay_404(client: TestClient) -> None:
    assert client.get("/v0/replays/nope").status_code == 404
    assert client.delete("/v0/replays/nope").status_code == 404


def _expire_lease(db: Path, replay_id: str) -> None:
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE jobs SET lease_expires_at=0 WHERE job_id=?", (replay_id,))


def test_lease_lapsing_after_restart_reads_failed(
    tmp_path: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restarted server first reads the job while the dead worker's lease is
    still current; the lapse after that must be noticed too."""
    monkeypatch.setattr(replays, "_run_replay_job", lambda *_a: None)  # the worker dies
    _make_capsule(tmp_path / "capsules", "run-1")
    resp = client.post("/v0/replays", json={"run_id": "run-1", "mode": "dry_run"})
    replay_id = resp.json()["replay_id"]
    replays._stores.clear()  # restart
    assert client.get(f"/v0/replays/{replay_id}").json()["status"] == "running"

    _expire_lease(tmp_path / "jobs.db", replay_id)

    body = client.get(f"/v0/replays/{replay_id}").json()
    assert body["status"] == "failed"
    assert "process restarted" in body["error"]


def test_running_replay_keeps_its_lease(
    tmp_path: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A replay that outlasts its lease is renewed, not declared interrupted."""
    from novafabric.replay._engine import ReplayEngine

    release = threading.Event()
    real_run = ReplayEngine.run

    def slow_run(self: ReplayEngine) -> object:
        release.wait(30)
        return real_run(self)

    monkeypatch.setattr(ReplayEngine, "run", slow_run)
    # Long enough that a heartbeat thread held up on a loaded machine does not let the lease lapse.
    monkeypatch.setattr(replays, "_LEASE_SECONDS", 2.0, raising=False)
    monkeypatch.setattr(replays, "_HEARTBEAT_SECONDS", 0.05, raising=False)
    _make_capsule(tmp_path / "capsules", "run-1")
    resp = client.post("/v0/replays", json={"run_id": "run-1", "mode": "dry_run"})
    replay_id = resp.json()["replay_id"]

    time.sleep(5.0)  # more than two lease periods
    during = client.get(f"/v0/replays/{replay_id}").json()["status"]
    store = JobStore(tmp_path / "jobs.db")
    lease = store.get(replay_id).lease_expires_at
    release.set()
    deadline = time.monotonic() + 30
    while store.get(replay_id).state is JobState.RUNNING and time.monotonic() < deadline:
        time.sleep(0.02)

    assert during == "running"
    assert lease is not None and time.time() < lease < time.time() + 60
    assert store.get(replay_id).state is JobState.SUCCEEDED


# ---------- in-process progress events stay bounded ----------


def _forget_events() -> None:
    replays._EVENTS.clear()
    replays._FINISHED.clear()


def _schedule_and_wait(client: TestClient, finished: queue.Queue[str]) -> str:
    resp = client.post("/v0/replays", json={"run_id": "run-1", "mode": "dry_run"})
    assert resp.status_code == 202, resp.text
    replay_id: str = resp.json()["replay_id"]
    assert finished.get(timeout=30) == replay_id
    return replay_id


def _track_finished(monkeypatch: pytest.MonkeyPatch) -> queue.Queue[str]:
    finished: queue.Queue[str] = queue.Queue()
    real_run = replays._run_replay_job

    def tracked(replay_id: str, *args: Any) -> None:
        try:
            real_run(replay_id, *args)
        finally:
            finished.put(replay_id)

    monkeypatch.setattr(replays, "_run_replay_job", tracked)
    return finished


def test_finished_event_logs_are_bounded(
    tmp_path: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the most recently finished replays keep their progress history; an
    older one still reads its outcome from the durable store."""
    monkeypatch.setattr(replays, "_MAX_FINISHED_EVENT_LOGS", 2, raising=False)
    _forget_events()
    finished = _track_finished(monkeypatch)
    _make_capsule(tmp_path / "capsules", "run-1")

    ids = [_schedule_and_wait(client, finished) for _ in range(4)]

    assert set(replays._EVENTS) == set(ids[-2:])
    recent = client.get(f"/v0/replays/{ids[-1]}/events").text
    assert "Replay complete." in recent
    old = client.get(f"/v0/replays/{ids[0]}/events", params={"Last-Event-ID": "1"}).text
    assert old == f'id: end\ndata: {{"event": "completed", "replay_id": "{ids[0]}"}}\n\n'
    assert client.get(f"/v0/replays/{ids[0]}").json()["status"] == "completed"


def test_running_replay_keeps_its_events_while_others_finish(
    tmp_path: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.replay._engine import ReplayEngine

    release = threading.Event()
    real_engine_run = ReplayEngine.run
    held: list[bool] = []

    def hold_first(self: ReplayEngine) -> object:
        if not held:
            held.append(True)
            release.wait(30)
        return real_engine_run(self)

    monkeypatch.setattr(ReplayEngine, "run", hold_first)
    monkeypatch.setattr(replays, "_MAX_FINISHED_EVENT_LOGS", 1, raising=False)
    _forget_events()
    finished = _track_finished(monkeypatch)
    _make_capsule(tmp_path / "capsules", "run-1")

    slow = client.post("/v0/replays", json={"run_id": "run-1", "mode": "dry_run"}).json()
    deadline = time.monotonic() + 30
    while not held and time.monotonic() < deadline:
        time.sleep(0.01)
    others = [_schedule_and_wait(client, finished) for _ in range(3)]

    assert set(replays._EVENTS) == {slow["replay_id"], others[-1]}
    release.set()
    assert finished.get(timeout=30) == slow["replay_id"]
    assert set(replays._EVENTS) == {slow["replay_id"]}


def test_the_stream_waits_for_the_last_event_of_a_replay_that_just_ended(
    tmp_path: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job's state is stored before its last event is logged. A stream that
    reads in between must not end without that event: its client would then be
    answered 200, not 204, after the last id it was sent."""
    logging_last, release = threading.Event(), threading.Event()
    real_push = replays._push_event
    real_read = replays._current_job
    ended_reads: list[str] = []

    def held_push(replay_id: str, event_type: str, data: dict[str, Any]) -> None:
        if event_type == "completed":
            logging_last.set()
            release.wait(30)
        real_push(replay_id, event_type, data)

    def counted_read(replay_id: str) -> Any:
        job = real_read(replay_id)
        if job.state is JobState.SUCCEEDED:
            ended_reads.append(replay_id)
            # The request's own read, one poll that must not end the stream, a
            # second poll: only then may the runner go on. No clock involved.
            if len(ended_reads) == 3:
                release.set()
        return job

    monkeypatch.setattr(replays, "_push_event", held_push)
    finished = _track_finished(monkeypatch)
    _make_capsule(tmp_path / "capsules", "run-1")
    resp = client.post("/v0/replays", json={"run_id": "run-1", "mode": "dry_run"})
    assert resp.status_code == 202, resp.text
    replay_id = resp.json()["replay_id"]
    assert logging_last.wait(30)
    monkeypatch.setattr(replays, "_current_job", counted_read)

    try:
        url = f"/v0/replays/{replay_id}/events"
        body = client.get(url).text
        assert "id: 2\n" in body, body
        assert client.get(url, params={"Last-Event-ID": "2"}).status_code == 204
    finally:
        release.set()
        assert finished.get(timeout=30) == replay_id


# ---------- request body types ----------


@pytest.mark.parametrize(
    "body",
    [
        {"run_id": 5, "mode": "dry_run"},
        {"run_id": True, "mode": "dry_run"},
        {"run_id": ["run-1"], "mode": "dry_run"},
        {"run_id": {"id": "run-1"}, "mode": "dry_run"},
        {"run_id": "run-1", "mode": 3},
        {"run_id": "run-1", "mode": ["dry_run"]},
        {"run_id": "run-1", "mode": {"name": "dry_run"}},
    ],
)
def test_a_non_string_field_is_a_client_error(
    tmp_path: Path, client: TestClient, body: dict[str, object]
) -> None:
    _make_capsule(tmp_path / "capsules", "run-1")

    resp = client.post("/v0/replays", json=body)

    assert resp.status_code == 400, resp.text
    assert JobStore(tmp_path / "jobs.db").list_jobs() == []


def test_a_failed_replay_records_no_error_text(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from novafabric.replay._engine import ReplayEngine

    def fail(self: ReplayEngine) -> None:
        raise OSError("/srv/secret/model-calls.jsonl is unreadable")

    monkeypatch.setattr(ReplayEngine, "run", fail)
    _make_capsule(tmp_path / "capsules", "run-1")
    replay_id = client.post(
        "/v0/replays", json={"run_id": "run-1", "mode": "dry_run"}
    ).json()["replay_id"]

    deadline = time.monotonic() + 30
    body = client.get(f"/v0/replays/{replay_id}").json()
    while body["status"] != "failed" and time.monotonic() < deadline:
        time.sleep(0.05)
        body = client.get(f"/v0/replays/{replay_id}").json()

    assert body["status"] == "failed"
    assert "replay failed" in body["error"]
    assert "/srv/secret" not in body["error"]
    assert "/srv/secret/model-calls.jsonl is unreadable" in caplog.text


def test_the_job_is_told_which_files_are_the_server_s_own(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: queue.Queue[tuple[object, ...]] = queue.Queue()
    monkeypatch.setattr(replays, "_run_replay_job", lambda *args: started.put(args))
    _make_capsule(tmp_path / "capsules", "run-1")

    client.post("/v0/replays", json={"run_id": "run-1", "mode": "dry_run"})

    assert started.get(timeout=30)[4] == (tmp_path / "registry.db",)


@pytest.mark.parametrize(
    ("outcome", "status"),
    [("aborted", "failed"), ("failure", "completed"), ("success", "completed")],
)
def test_an_aborted_replay_is_a_failed_job(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
    status: str,
) -> None:
    """A refused or cut-short replay must not leave a job that reads ``completed``."""
    from novafabric.replay._engine import ReplayEngine
    from novafabric.replay._result import ReplayResult

    error = {"type": "HermeticUnavailable", "message": "bubblewrap is not on PATH"}
    result = ReplayResult(
        replay_id="r",
        replay_of_run_id="run-1",
        mode="forensic",
        status=outcome,
        start_time="2026-01-01T00:00:00+00:00",
        end_time="2026-01-01T00:00:00+00:00",
        duration_ms=0,
        policy_flags_used=[],
        env_warnings=[],
        error=None if outcome == "success" else error,
    )
    monkeypatch.setattr(ReplayEngine, "run", lambda _self: result)
    _make_capsule(tmp_path / "capsules", "run-1")
    resp = client.post("/v0/replays", json={"run_id": "run-1", "mode": "forensic"})
    assert resp.status_code == 202, resp.text
    replay_id = resp.json()["replay_id"]

    stream = client.get(f"/v0/replays/{replay_id}/events").text
    body = client.get(f"/v0/replays/{replay_id}").json()

    assert body["status"] == status
    assert stream.rstrip().endswith(f'{{"event": "{status}", "replay_id": "{replay_id}"}}')
    job = JobStore(tmp_path / "jobs.db").get(replay_id)
    assert job.result is not None and job.result["report"]["status"] == outcome
    if outcome == "aborted":
        assert "HermeticUnavailable: bubblewrap is not on PATH" in body["error"]
    else:
        assert body["error"] is None
