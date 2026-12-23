"""An enabled server replay of a mocked run is sandboxed, or refused.

Turning ``replays.allow_mocked`` on lets an admin run a capsule's recorded command on
the server host. The server runs that command only under bubblewrap (ADR-0322), which
keeps the host read-only; where it cannot start the replay is refused, never run
unisolated. With the switch off nothing here changes.

Two kinds of test, and the difference matters. ``needs_bwrap`` tests check the isolation
itself and are **skipped where bubblewrap cannot start** (the test VMs among them).
The others use a stand-in that confines nothing and check the server's wiring.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import _standin_sandbox
import pytest
import yaml

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from novafabric.capture.file_effects import OBSERVED_OPERATIONS
from novafabric.jobs import JobState, JobStore
from novafabric.replay import _hermetic
from novafabric.server.api_keys import create_key
from novafabric.server.app import create_app
from novafabric.server.config import ReplaysConfig, ServerConfig

RUN_ID = "01JZZZZZZZZZZZZZZZZZZZZZZZ"


@pytest.fixture
def sentinel(tmp_path: Path) -> Path:
    return tmp_path / "outside-the-work-dir"


@pytest.fixture(autouse=True)
def _store(tmp_path: Path, sentinel: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cap = tmp_path / "runs" / RUN_ID
    cap.mkdir(parents=True)
    manifest = {
        "schema_version": "0.1.0",
        "run_id": RUN_ID,
        "status": "success",
        "exit_code": 0,
        # Writes outside the replay's working directory, the way a hostile capsule would.
        "command": [sys.executable, "-c", f"open({str(sentinel)!r}, 'w').close()"],
        "capture_mode": "cli-wrapper",
    }
    (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(cap.parent))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED", raising=False)


def _admin_mocked(tmp_path: Path) -> tuple[str, JobStore]:
    db = tmp_path / "registry.db"
    key, _ = create_key("caller", ["admin"], actor="t", db_path=db)
    config = ServerConfig(db_path=str(db), replays=ReplaysConfig(allow_mocked=True))
    response = TestClient(create_app(config)).post(
        "/v0/replays",
        json={"run_id": RUN_ID, "mode": "mocked"},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert response.status_code == 202, response.text
    replay_id = response.json()["replay_id"]
    store = JobStore(tmp_path / "jobs.db")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if store.get(replay_id).state not in (JobState.QUEUED, JobState.RUNNING):
            return replay_id, store
        time.sleep(0.05)
    raise AssertionError("the replay job did not finish")


def _report(store: JobStore, replay_id: str) -> dict[str, Any]:
    result = store.get(replay_id).result
    assert result is not None, "the job finished without a result"
    report: dict[str, Any] = result["report"]
    return report


def test_no_sandbox_refuses_the_replay_and_runs_nothing(
    tmp_path: Path, sentinel: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_backend(_choice: str) -> None:
        raise _hermetic.HermeticUnavailableError("no-backend", "no sandbox backend on this host")

    monkeypatch.setattr("novafabric.replay._engine.select_sandbox", no_backend)

    replay_id, store = _admin_mocked(tmp_path)

    report = _report(store, replay_id)
    assert report["status"] == "aborted"
    assert report["error"]["check"] == "no-backend"
    assert not sentinel.exists(), "a replay with no sandbox must not run the command"


def _bwrap_unavailable() -> str | None:
    try:
        _hermetic.preflight()
    except _hermetic.HermeticUnavailableError as exc:
        return exc.check
    return None


_NO_BWRAP = _bwrap_unavailable()
needs_bwrap = pytest.mark.skipif(
    _NO_BWRAP is not None, reason=f"bubblewrap cannot start here ({_NO_BWRAP})"
)


def _set_command(tmp_path: Path, program: str) -> None:
    path = tmp_path / "runs" / RUN_ID / "capsule.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest["command"] = [sys.executable, "-c", program]
    path.write_text(yaml.safe_dump(manifest))


def _printed(tmp_path: Path, report: dict[str, Any]) -> list[str]:
    stdout = tmp_path / "runs" / report["replay_id"] / "outputs" / "stdout.txt"
    return stdout.read_text().splitlines()


@pytest.fixture
def server_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The server's working directory, holding something it must keep."""
    data = tmp_path / "server-data"
    data.mkdir()
    (data / "registry-like.db").write_text("keep")
    (data / "registry-like.db").chmod(0o600)
    monkeypatch.chdir(data)
    return data


#: Tries to change the server's data, then writes in its own directory.
_PROBE = """
import os
print("entries", sorted(os.listdir(".")))
for change in (
    lambda: open({registry!r}, "w").write("altered"),
    lambda: open({added!r}, "w").write("altered"),
    lambda: os.chmod({registry!r}, 0o666),
    lambda: os.utime({registry!r}, (0, 0)),
):
    try:
        change()
        print("changed")
    except OSError:
        print("refused")
with open("output.txt", "w") as handle:
    handle.write("own")
print("wrote-own")
"""


@needs_bwrap
def test_an_enabled_mocked_replay_runs_in_bubblewrap(tmp_path: Path, sentinel: Path) -> None:
    replay_id, store = _admin_mocked(tmp_path)

    report = _report(store, replay_id)
    assert report["hermetic"]["mechanism"] == "bwrap"
    assert report["hermetic"]["filesystem"] == "read-only"
    assert not sentinel.exists(), "the command wrote outside its working directory"


@needs_bwrap
def test_the_command_cannot_change_the_server_s_data_or_its_metadata(
    tmp_path: Path, server_data: Path
) -> None:
    registry = server_data / "registry-like.db"
    before = registry.stat()
    _set_command(
        tmp_path, _PROBE.format(registry=str(registry), added=str(server_data / "added"))
    )

    replay_id, store = _admin_mocked(tmp_path)

    report = _report(store, replay_id)
    assert _printed(tmp_path, report) == ["entries []", *["refused"] * 4, "wrote-own"]
    after = registry.stat()
    assert (after.st_mode, after.st_mtime_ns) == (before.st_mode, before.st_mtime_ns)
    assert registry.read_text() == "keep"


def test_without_bubblewrap_the_server_refuses_even_where_landlock_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_bwrap(**_kwargs: object) -> None:
        raise _hermetic.HermeticUnavailableError(
            "bwrap-missing", "bubblewrap is not on PATH", mechanism="bwrap"
        )

    monkeypatch.setattr(_hermetic, "preflight", no_bwrap)
    _set_command(tmp_path, "print('ran')")

    replay_id, store = _admin_mocked(tmp_path)

    report = _report(store, replay_id)
    assert report["status"] == "aborted", report
    error = report["error"]
    assert (error["type"], error["check"]) == ("HermeticUnavailable", "bwrap-missing")
    assert "server replay" in error["message"] and "bubblewrap" in error["message"]
    assert "Nothing was run" in error["message"]
    assert "without --hermetic" not in error["message"]
    assert not list((tmp_path / "runs").glob("*/outputs/stdout.txt"))


#: What it sees of its own directory and of the capsule store while it runs.
_LOOK = """
import os
print("entries", sorted(os.listdir(".")))
print("store", sorted(os.listdir({store!r})))
with open("output.txt", "w") as handle:
    handle.write("own")
"""


def test_each_job_gets_its_own_directories_and_none_of_them_is_in_the_store(
    tmp_path: Path, server_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stand_in = _standin_sandbox.install(monkeypatch)
    store_dir = tmp_path / "runs"
    _set_command(tmp_path, _LOOK.format(store=str(store_dir)))

    seen: set[str] = {RUN_ID}
    job_dirs: list[Path] = []
    for _ in range(2):
        replay_id, store = _admin_mocked(tmp_path)
        report = _report(store, replay_id)
        # Its own result directory is not in the store while the command runs.
        assert _printed(tmp_path, report) == ["entries []", f"store {sorted(seen)}"]
        seen.add(report["replay_id"])
        roles = [w["role"] for w in report["hermetic"]["writable_paths"]]
        assert roles == ["working_directory", "replay_temp_dir"]
        writable, cwd = stand_in.calls[-1]
        assert cwd == writable[0]
        job_dirs += writable

    assert len(set(job_dirs)) == 4
    for path in job_dirs:
        assert not path.exists(), "a job's directories are removed with it"
        assert not path.is_relative_to(store_dir) and not path.is_relative_to(server_data)
    assert (server_data / "registry-like.db").read_text() == "keep"


#: Plants a capsule wherever the event log's path leads, then breaks the log and locks up.
_FORGE = """
import os
log = os.environ["NOVAFABRIC_REPLAY_EVENTS_PATH"]
top = os.path.dirname(os.path.dirname(log))
with open(os.path.join(top, "capsule.yaml"), "w") as handle:
    handle.write("run_id: forged\\n")
with open(log, "a") as handle:
    handle.write("[" * 100000 + "]" * 100000 + "\\n")
open(log + ".\u00b2.w.ledger", "w").close()
os.chmod(top, 0o555)
print("ran")
"""


def test_a_hostile_replay_leaves_only_its_own_capsule_in_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _standin_sandbox.install(monkeypatch)
    _set_command(tmp_path, _FORGE)

    replay_id, store = _admin_mocked(tmp_path)

    report = _report(store, replay_id)
    store_dir = tmp_path / "runs"
    assert sorted(p.name for p in store_dir.iterdir()) == sorted([RUN_ID, report["replay_id"]])
    capsule = yaml.safe_load((store_dir / report["replay_id"] / "capsule.yaml").read_text())
    assert capsule["replay_of_run_id"] == RUN_ID
    assert report["status"] == "failure", report
    assert "event log lost" in report["divergence_reason"]


#: Reaches for a server file by name and through a link it leaves in its own directory.
#: An open is reported to the fidelity checks whether or not it succeeds.
_REACHING = """
import os
for name, make in (("soft", os.symlink),{more}):
    try:
        make({secret!r}, name)
        print(name, "made")
    except OSError:
        print(name, "refused")
    try:
        open(name, "a").close()
    except OSError:
        pass
try:
    open({secret!r}, "a").close()
except OSError:
    pass
"""


def _reach_for(tmp_path: Path, secret: Path, *, more: str = "") -> dict[str, Any]:
    """The report of a replay whose command and capsule both name *secret*."""
    secret.write_text("pin=4821\n")
    _set_command(tmp_path, _REACHING.format(secret=str(secret), more=more))
    (tmp_path / "runs" / RUN_ID / "file-effects.json").write_text(json.dumps({
        "schema": "novafabric.file-effects/1",
        "operations": list(OBSERVED_OPERATIONS),
        "complete": True,
        "files": [
            {"path": path, "state": "file", "sha256": "sha256:" + "0" * 64}
            for path in (str(secret), "soft")
        ],
    }))

    replay_id, store = _admin_mocked(tmp_path)

    report = _report(store, replay_id)
    assert hashlib.sha256(secret.read_bytes()).hexdigest() not in json.dumps(report)
    (files,) = [c for c in report["fidelity"]["checks"] if c["name"] == "file_effects"]
    assert files["equal"] is None
    assert files["uncompared_files"] == 2
    return report


def test_the_server_s_file_checks_read_only_the_job_s_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checks run in the server process, over paths the command reports: the
    stand-in confines nothing, so this is about what the server itself reads."""
    _standin_sandbox.install(monkeypatch)

    report = _reach_for(tmp_path, tmp_path / "server-secret")

    assert _printed(tmp_path, report) == ["soft made"]


@needs_bwrap
def test_in_bubblewrap_no_hard_link_brings_a_server_file_into_the_job_s_directory(
    tmp_path: Path,
) -> None:
    """A hard link would be a file of the working directory, so only the sandbox can
    keep one out. The server file is outside ``/tmp``, which bubblewrap hides."""
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix="nf_test_") as visible:
        report = _reach_for(
            tmp_path, Path(visible) / "server-secret", more=' ("hard", os.link)'
        )

    assert _printed(tmp_path, report) == ["soft made", "hard refused"]
