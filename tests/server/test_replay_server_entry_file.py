"""A server replay reads no file a capsule names to decide whether it can re-run it.

An adapter capsule records the entry file of its process and that file's SHA-256, and
``nova replay`` re-runs it only when the file on the host still matches. Run for a
caller of the server, the same comparison would answer whether a server file exists
and whether it has a digest the capsule chose. The server therefore does not read it.
On the command line, over the user's own files, nothing changes.
"""

from __future__ import annotations

import builtins
import hashlib
import io
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from novafabric.jobs import JobState, JobStore
from novafabric.replay._replayability import require_reexecution_plan
from novafabric.server.api_keys import create_key
from novafabric.server.app import create_app
from novafabric.server.config import ServerConfig

RUN_ID = "01JZZZZZZZZZZZZZZZZZZZZZZZ"
_CONTENT = b"pin=4821\n"


@pytest.fixture(autouse=True)
def _environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "runs" / RUN_ID).mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


def _manifest(secret: Path, content: bytes) -> dict[str, Any]:
    """An adapter capsule whose entry file is *secret*, claimed to hold *content*."""
    return {
        "schema_version": "0.1.0",
        "run_id": RUN_ID,
        "status": "success",
        "exit_code": 0,
        "command": ["@langgraph:demo"],
        "capture_mode": "sdk-decorator",
        "facets": {"process_invocation": {
            "schema_version": "0.1.0",
            "argv": [sys.executable, str(secret)],
            "entry_kind": "script",
            "entry": secret.name,
            "entry_file": str(secret),
            "entry_sha256": "sha256:" + hashlib.sha256(content).hexdigest(),
            "cwd": str(secret.parent),
            "stdin_isatty": False,
            "adapter_run_ordinal": 1,
            "host_modules": [],
        }},
    }


def _spy_on(monkeypatch: pytest.MonkeyPatch, root: Path) -> list[str]:
    seen: list[str] = []

    def spy(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(path: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(path, (str, bytes, os.PathLike)):
                if os.path.normpath(os.fsdecode(path)).startswith(str(root)):
                    seen.append(f"{name} {os.fsdecode(path)}")
            return real(path, *args, **kwargs)

        return wrapper

    for module, name in ((os, "open"), (os, "stat"), (os, "lstat"), (io, "open"),
                         (builtins, "open")):
        monkeypatch.setattr(module, name, spy(name, getattr(module, name)))
    return seen


def _dry_run(tmp_path: Path) -> dict[str, Any]:
    """The report of a ``writer``'s dry run, with ``replays.allow_mocked`` off."""
    db = tmp_path / "registry.db"
    key, _ = create_key(f"caller-{time.monotonic_ns()}", ["writer"], actor="t", db_path=db)
    response = TestClient(create_app(ServerConfig(db_path=str(db)))).post(
        "/v0/replays",
        json={"run_id": RUN_ID, "mode": "dry_run"},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert response.status_code == 202, response.text
    replay_id = response.json()["replay_id"]
    store = JobStore(tmp_path / "jobs.db")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        job = store.get(replay_id)
        if job.state not in (JobState.QUEUED, JobState.RUNNING):
            assert job.result is not None, "the job finished without a result"
            report: dict[str, Any] = job.result["report"]
            return report
        time.sleep(0.05)
    raise AssertionError("the replay job did not finish")


def test_a_dry_run_tells_the_caller_nothing_about_a_server_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "server-data"
    directory.mkdir()
    secret = directory / "secret.py"
    manifest_path = tmp_path / "runs" / RUN_ID / "capsule.yaml"
    seen = _spy_on(monkeypatch, directory)

    answers = []
    # The file holds what the capsule claims, holds something else, does not exist.
    for held, claimed in ((_CONTENT, _CONTENT), (_CONTENT, b"guess\n"), (None, _CONTENT)):
        if held is None:
            os.unlink(secret)
        else:
            with io.FileIO(secret, "w") as handle:
                handle.write(held)
        with io.FileIO(manifest_path, "w") as handle:
            handle.write(yaml.safe_dump(_manifest(secret, claimed)).encode())
        seen.clear()

        report = _dry_run(tmp_path)

        assert seen == []
        answers.append((report["status"], report["error"]["type"], report["error"]["message"]))

    assert answers[0] == answers[1] == answers[2]
    assert "guard: entry_not_verifiable" in answers[0][2]


def test_the_same_capsule_is_still_re_runnable_on_the_command_line(tmp_path: Path) -> None:
    secret = tmp_path / "agent.py"
    secret.write_bytes(_CONTENT)

    plan = require_reexecution_plan(_manifest(secret, _CONTENT), "mocked")

    assert plan.source == "process_invocation"
