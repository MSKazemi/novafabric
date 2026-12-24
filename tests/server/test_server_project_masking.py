"""Server side of the project maskers (ADR-0135): upload names and what a job reports."""

from __future__ import annotations

import io
import json
import sys
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path

import _standin_sandbox
import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.jobs import JobState, JobStore  # noqa: E402
from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ReplaysConfig, ServerConfig  # noqa: E402
from novafabric.server.routes import replays  # noqa: E402

RUN_ID = "01JZZZZZZZZZZZZZZZZZZZZZZZ"


@pytest.mark.parametrize("run_id", [".novafabric", ".NovaFabric", ".deleting", ".Deleting"])
def test_an_upload_cannot_take_the_project_directory_name(tmp_path: Path, run_id: str) -> None:
    """A store that is also the working directory would read the upload as its config."""
    store = tmp_path / "capsules"
    store.mkdir()
    app = create_app(ServerConfig(db_path=str(tmp_path / "registry.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: store
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("capsule.yaml", yaml.safe_dump({"run_id": run_id, "status": "success"}))
        zf.writestr("masking.yaml", "masking: {}\n")

    response = TestClient(app).post(
        "/v0/capsules", files={"capsule": ("c.zip", buf.getvalue(), "application/zip")}
    )

    assert response.status_code == 400, response.text
    assert [p.name for p in store.iterdir() if p.name != ".ingest-tmp"] == []


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    capsule = tmp_path / "runs" / RUN_ID
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({
        "schema_version": "0.1.0", "run_id": RUN_ID, "status": "success", "exit_code": 0,
        "command": [sys.executable, "-c", "print('x')"], "capture_mode": "cli-wrapper",
    }))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsule.parent))
    _standin_sandbox.install(monkeypatch)
    project = tmp_path / "server-cwd"
    (project / ".novafabric").mkdir(parents=True)
    (project / ".novafabric" / "masking.yaml").write_text(
        "masking:\n  enabled: true\n  maskers:\n    - id: private_package.maskers:Nope\n"
    )
    monkeypatch.chdir(project)
    config = ServerConfig(
        insecure_no_auth=True,
        db_path=str(tmp_path / "registry.db"),
        replays=ReplaysConfig(allow_mocked=True),
    )
    with TestClient(create_app(config)) as client:
        yield client


def test_a_masking_failure_reaches_readers_without_its_detail(
    server: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logged: list[str] = []
    monkeypatch.setattr(replays.logger, "warning", lambda msg, *args: logged.append(msg % args))
    response = server.post("/v0/replays", json={"run_id": RUN_ID, "mode": "mocked"})
    assert response.status_code == 202, response.text
    replay_id = response.json()["replay_id"]
    deadline = time.monotonic() + 60
    job = JobStore(tmp_path / "jobs.db").get(replay_id)
    while job.state in (JobState.QUEUED, JobState.RUNNING) and time.monotonic() < deadline:
        time.sleep(0.05)
        job = JobStore(tmp_path / "jobs.db").get(replay_id)

    assert job.result is not None, job.error
    error = job.result["report"]["error"]
    assert error["type"] == "MaskingPipelineError"
    for shown in (json.dumps(job.result), json.dumps(replays._EVENTS[replay_id])):
        assert "private_package" not in shown
    assert any("private_package" in line for line in logged)  # the operator still learns why
