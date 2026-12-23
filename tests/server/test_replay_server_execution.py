"""The server runs a capsule's recorded command only when the operator allows it.

A ``mocked`` replay re-runs ``capsule.yaml:command`` on the host that schedules
it, with that process's environment. Capsules are uploaded by writers, so on the
server it is off unless ``replays.allow_mocked`` is set, and needs ``admin``.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import _standin_sandbox
import pytest
import yaml

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from novafabric.jobs import JobState, JobStore
from novafabric.server.api_keys import create_key
from novafabric.server.app import create_app
from novafabric.server.config import ReplaysConfig, ServerConfig

RUN_ID = "01JZZZZZZZZZZZZZZZZZZZZZZZ"
_ENV = "NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED"


_MARKER = "ran-the-command"


def _ran(tmp_path: Path) -> bool:
    """Whether a replay ran the command: its replay capsule holds what it printed."""
    return any(
        _MARKER in p.read_text() for p in (tmp_path / "runs").glob("*/outputs/stdout.txt")
    )


@pytest.fixture(autouse=True)
def _store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cap = tmp_path / "runs" / RUN_ID
    cap.mkdir(parents=True)
    manifest = {
        "schema_version": "0.1.0",
        "run_id": RUN_ID,
        "status": "success",
        "exit_code": 0,
        "command": [sys.executable, "-c", f"print({_MARKER!r})"],
        "capture_mode": "cli-wrapper",
    }
    (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(cap.parent))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv(_ENV, raising=False)
    _standin_sandbox.install(monkeypatch)  # wiring only: nothing is confined


def _post(tmp_path: Path, role: str, mode: str, *, allow: bool):  # type: ignore[no-untyped-def]
    db = tmp_path / "registry.db"
    key, _ = create_key("caller", [role], actor="t", db_path=db)
    config = ServerConfig(db_path=str(db), replays=ReplaysConfig(allow_mocked=allow))
    client = TestClient(create_app(config))
    return client.post(
        "/v0/replays",
        json={"run_id": RUN_ID, "mode": mode},
        headers={"Authorization": f"Bearer {key}"},
    )


def _finish(tmp_path: Path, replay_id: str) -> JobState:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        state = JobStore(tmp_path / "jobs.db").get(replay_id).state
        if state not in (JobState.QUEUED, JobState.RUNNING):
            return state
        time.sleep(0.05)
    raise AssertionError("the replay job did not finish")


def test_server_execution_is_off_by_default() -> None:
    assert ServerConfig().replays.allow_mocked is False


@pytest.mark.parametrize("role", ["writer", "admin"])
def test_mocked_is_refused_for_every_role_while_off(
    tmp_path: Path, role: str
) -> None:
    response = _post(tmp_path, role, "mocked", allow=False)

    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "server_execution_disabled"
    assert "replays.allow_mocked" in error["message"]
    assert not (tmp_path / "jobs.db").exists()  # nothing was queued
    assert not _ran(tmp_path)


def test_a_writer_cannot_run_the_command_when_it_is_on(tmp_path: Path) -> None:
    response = _post(tmp_path, "writer", "mocked", allow=True)

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "forbidden"
    assert not (tmp_path / "jobs.db").exists()
    assert not _ran(tmp_path)


def test_an_admin_runs_the_command_when_it_is_on(tmp_path: Path) -> None:
    response = _post(tmp_path, "admin", "mocked", allow=True)

    assert response.status_code == 202, response.text
    _finish(tmp_path, response.json()["replay_id"])
    assert _ran(tmp_path)


@pytest.mark.parametrize("mode", ["forensic", "dry_run"])
def test_a_writer_keeps_the_modes_that_run_nothing(
    tmp_path: Path, mode: str
) -> None:
    response = _post(tmp_path, "writer", mode, allow=False)

    assert response.status_code == 202, response.text
    assert _finish(tmp_path, response.json()["replay_id"]) is JobState.SUCCEEDED
    assert not _ran(tmp_path)


def test_the_environment_variable_turns_it_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_ENV, "true")

    assert ServerConfig().replays.allow_mocked is True
