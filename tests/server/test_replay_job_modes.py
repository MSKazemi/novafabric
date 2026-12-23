"""A replay mode decides what runs: ``dry_run`` plans, an unknown mode is refused.

The captured command prints a marker, so "did not run" is observable.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import _standin_sandbox
import pytest
import yaml
from _seal_capsule import seal_in_place
from typer.testing import CliRunner

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from novafabric.cli.main import app as cli
from novafabric.jobs import JobState, JobStore
from novafabric.replay import ReplayEngine, ReplayFlags
from novafabric.replay._errors import UnknownReplayModeError
from novafabric.server.app import create_app
from novafabric.server.config import ReplaysConfig, ServerConfig
from novafabric.server.routes import replays

RUN_ID = "01JZZZZZZZZZZZZZZZZZZZZZZZ"


_MARKER = "ran-the-command"


def _ran(tmp_path: Path) -> bool:
    """Whether a replay ran the command: its replay capsule holds what it printed."""
    return any(
        _MARKER in p.read_text() for p in tmp_path.glob("*/*/outputs/stdout.txt")
    )


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "runs" / RUN_ID
    (cap / "outputs").mkdir(parents=True)
    (cap / "outputs" / "stdout.txt").write_text("recorded\n")
    manifest = {
        "schema_version": "0.1.0",
        "run_id": RUN_ID,
        "status": "success",
        "exit_code": 0,
        "command": [sys.executable, "-c", f"print({_MARKER!r})"],
        "capture_mode": "cli-wrapper",
    }
    (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return cap


@pytest.fixture
def server(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsule.parent))
    _standin_sandbox.install(monkeypatch)
    config = ServerConfig(
        insecure_no_auth=True,
        db_path=str(tmp_path / "registry.db"),
        replays=ReplaysConfig(allow_mocked=True),
    )
    with TestClient(create_app(config)) as client:
        yield client


def _report(server: TestClient, jobs_db: Path, mode: str) -> dict[str, Any]:
    response = server.post("/v0/replays", json={"run_id": RUN_ID, "mode": mode})
    assert response.status_code == 202, response.text
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        job = JobStore(jobs_db).get(response.json()["replay_id"])
        if job.state not in (JobState.QUEUED, JobState.RUNNING):
            assert job.result is not None, job.error
            return job.result["report"]
        time.sleep(0.05)
    raise AssertionError("the replay job did not finish")


def test_a_mocked_job_runs_the_command(server: TestClient, tmp_path: Path) -> None:
    """The control: the marker appears when a replay runs the command."""
    _report(server, tmp_path / "jobs.db", "mocked")

    assert _ran(tmp_path)


def test_a_dry_run_job_is_nova_replay_dry_run(
    server: TestClient, capsule: Path, tmp_path: Path
) -> None:
    job = _report(server, tmp_path / "jobs.db", "dry_run")
    out = tmp_path / "cli"
    result = CliRunner().invoke(cli, ["replay", str(capsule), "-o", str(out), "--dry-run"])
    (replay_dir,) = out.iterdir()
    cli_report = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())

    assert result.exit_code == 0, result.output
    for key in ("mode", "status", "policy_flags_used", "error", "capsule_seal"):
        assert job.get(key) == cli_report.get(key), key
    assert job["status"] == "dry_run"
    assert not _ran(tmp_path)


def test_a_dry_run_job_refuses_a_broken_seal(
    server: TestClient, capsule: Path, tmp_path: Path
) -> None:
    seal_in_place(capsule, tmp_path / "keys")
    (capsule / "outputs" / "stdout.txt").write_text("edited\n")

    report = _report(server, tmp_path / "jobs.db", "dry_run")

    assert report["error"]["type"] == "CapsuleSealInvalid", report
    assert not _ran(tmp_path)


@pytest.mark.parametrize("mode", ["shadow", "intervention", "anything"])
def test_a_mode_the_route_does_not_have_is_a_400(
    server: TestClient, tmp_path: Path, mode: str
) -> None:
    response = server.post("/v0/replays", json={"run_id": RUN_ID, "mode": mode})

    assert response.status_code == 400, response.text
    assert not _ran(tmp_path)


def test_a_job_with_an_unknown_mode_fails_without_running(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job runner itself, so a mode that got into the store runs nothing."""
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    store = JobStore(tmp_path / "jobs.db")
    store.enqueue("replay", {"run_id": RUN_ID, "mode": "shadow"}, max_attempts=1, job_id="j1")
    assert store.claim_job("j1", "worker", lease_seconds=60) is not None

    replays._run_replay_job("j1", "worker", capsule, "shadow")

    assert store.get("j1").state is JobState.FAILED
    assert not _ran(tmp_path)


@pytest.mark.parametrize("mode", ["shadow", "dry_run", ""])
def test_the_engine_refuses_an_unknown_mode(
    capsule: Path, tmp_path: Path, mode: str
) -> None:
    flags = ReplayFlags(mode=mode)  # type: ignore[arg-type]

    with pytest.raises(UnknownReplayModeError):
        ReplayEngine(capsule, flags, base_dir=tmp_path / "out").run()

    assert not _ran(tmp_path)
    assert not (tmp_path / "out").exists()
