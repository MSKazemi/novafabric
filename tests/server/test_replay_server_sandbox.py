"""An enabled server replay of a mocked run is sandboxed, or refused.

Turning ``replays.allow_mocked`` on lets an admin run a capsule's recorded command on
the server host. The server runs that command only under bubblewrap (ADR-0322), which
keeps the host read-only; where it cannot start the replay is refused, never run
unisolated. With the switch off nothing here changes.

Two kinds of test, and the difference matters. ``needs_bwrap`` tests check the isolation
itself and are **skipped where bubblewrap cannot start** (the test VMs among them);
CI's ``integration`` job runs them as root, where a skip fails.
The others use a stand-in that confines nothing and check the server's wiring.
"""

from __future__ import annotations

import builtins
import hashlib
import json
import os
import pwd
import shutil
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import _standin_sandbox
import pytest
import yaml

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.capture.file_effects import OBSERVED_OPERATIONS
from novafabric.cli.main import app as cli_app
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


def _admin_mocked(
    tmp_path: Path, run_id: str = RUN_ID, **extra: object
) -> tuple[str, JobStore]:
    db = tmp_path / "registry.db"
    key, _ = create_key("caller", ["admin"], actor="t", db_path=db)
    config = ServerConfig(db_path=str(db), replays=ReplaysConfig(allow_mocked=True))
    response = TestClient(create_app(config)).post(
        "/v0/replays",
        json={"run_id": run_id, "mode": "mocked", **extra},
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
_skip_without_bwrap = pytest.mark.skipif(
    _NO_BWRAP is not None, reason=f"bubblewrap cannot start here ({_NO_BWRAP})"
)


def needs_bwrap(test: Any) -> Any:
    return pytest.mark.bwrap_e2e(_skip_without_bwrap(test))


@pytest.fixture
def outside_tmp() -> Iterator[Path]:
    """A directory bubblewrap does not hide by itself. ``Path.home()`` is one the suite
    made under ``/tmp``, so this is in the account's real home."""
    account = Path(pwd.getpwuid(os.getuid()).pw_dir)
    with tempfile.TemporaryDirectory(dir=account, prefix="nf_test_") as top:
        root = Path(top).resolve()
        assert not any(root.is_relative_to(d) for d in _hermetic.MASKED_DIRS), root
        yield root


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


#: Dials a listener of the server's host, then one it starts itself.
_CONNECT = """
import socket
try:
    socket.create_connection(("127.0.0.1", {port}), timeout=5).close()
    print("host connected")
except OSError:
    print("host stopped")
with socket.create_server(("127.0.0.1", 0)) as own:
    socket.create_connection(own.getsockname(), timeout=5).close()
    print("own connected")
"""


@needs_bwrap
def test_the_command_cannot_connect_to_the_server_s_host(tmp_path: Path) -> None:
    """The sandbox has its own loopback: it reaches its own listeners, not the host's."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(5)
        address = listener.getsockname()
        # The listener does answer a caller outside the sandbox.
        with socket.create_connection(address, timeout=5):
            listener.accept()[0].close()
        _set_command(tmp_path, _CONNECT.format(port=address[1]))

        replay_id, store = _admin_mocked(tmp_path)

        listener.settimeout(0.5)
        with pytest.raises(TimeoutError):
            listener.accept()
    report = _report(store, replay_id)
    assert _printed(tmp_path, report) == ["host stopped", "own connected"]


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
    tmp_path: Path, outside_tmp: Path
) -> None:
    """A hard link would be a file of the working directory, so only the sandbox can
    keep one out. The server file is outside ``/tmp``, which bubblewrap hides."""
    report = _reach_for(tmp_path, outside_tmp / "server-secret", more=' ("hard", os.link)')

    assert _printed(tmp_path, report) == ["soft made", "hard refused"]


#: Prints, per path, whether it can be opened; a directory, whether it can be listed.
_READ = """
import os
for name, path in {targets!r}:
    try:
        os.listdir(path) if os.path.isdir(path) else open(path, "rb").close()
        print(name, "read")
    except OSError:
        print(name, "hidden")
for name, path in (("root", "/added"), ("system", "/usr/lib/added")):
    try:
        open(path, "w").close()
        print(name, "written")
    except OSError:
        print(name, "refused")
"""


@pytest.fixture
def server_home(tmp_path: Path, outside_tmp: Path) -> Iterator[Path]:
    """A server's store, data, state and configuration, outside ``/tmp``."""
    root = outside_tmp
    shutil.copytree(tmp_path / "runs", root / "runs")
    for name in ("runs/other-run", "data", "state", "config"):
        (root / name).mkdir()
    for name in ("runs/other-run/capsule.yaml", "data/registry.db", "state/audit.jsonl",
                 "config/server.yaml", "config/signing.key", "unrelated.txt"):
        (root / name).write_text("server only")
    # Its own context: undone before the suite checks that data roots stay under tmp.
    with pytest.MonkeyPatch.context() as env:
        env.chdir(root / "data")
        env.setenv("NOVAFABRIC_CAPSULE_DIR", str(root / "runs"))
        env.setenv("NOVAFABRIC_HOME", str(root / "state"))
        yield root


@needs_bwrap
def test_the_command_cannot_read_the_server_s_files(
    tmp_path: Path, server_home: Path
) -> None:
    targets = [
        (name, str(server_home / path))
        for name, path in (
            ("store", "runs"),
            ("other_capsule", "runs/other-run/capsule.yaml"),
            ("own_capsule", f"runs/{RUN_ID}/capsule.yaml"),
            ("registry", "data/registry.db"),
            ("state", "state/audit.jsonl"),
            ("config", "config/server.yaml"),
            ("key", "config/signing.key"),
            ("unrelated", "unrelated.txt"),
        )
    ] + [("server_root", str(server_home)), ("accounts", "/etc/passwd")]
    assert all(os.path.exists(path) for _, path in targets), targets
    _set_command(server_home, _READ.format(targets=targets))

    replay_id, store = _admin_mocked(tmp_path)

    report = _report(store, replay_id)
    assert report["hermetic"]["mechanism"] == "bwrap"
    assert _printed(server_home, report) == [
        *[f"{name} hidden" for name, _ in targets], "root refused", "system refused",
    ], report


#: The interpreter, its libraries, ``novafabric``, a child, a shell and its own file.
_NEEDS = """
import ctypes, json, sqlite3, ssl, subprocess, sys
print("dispatcher", "novafabric.replay._dispatcher" in sys.modules)
import pydantic, yaml
print(subprocess.run([sys.executable, "-c", "import novafabric; print('child')"],
                     capture_output=True, text=True).stdout.strip())
print(subprocess.run(["/bin/sh", "-c", "echo shell"], capture_output=True, text=True).stdout.strip())
open("own.txt", "w").write("own")
print(open("own.txt").read())
"""


@needs_bwrap
def test_what_the_recorded_program_needs_is_readable(tmp_path: Path) -> None:
    _set_command(tmp_path, _NEEDS)

    replay_id, store = _admin_mocked(tmp_path)

    report = _report(store, replay_id)
    assert report["status"] == "success", report
    assert _printed(tmp_path, report) == ["dispatcher True", "child", "shell", "own"]


def test_the_server_hands_its_sandbox_a_list_of_what_may_be_read(
    tmp_path: Path, server_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stand_in = _standin_sandbox.install(monkeypatch)
    _set_command(tmp_path, "print('ran')")

    replay_id, store = _admin_mocked(tmp_path)

    assert _printed(tmp_path, _report(store, replay_id)) == ["ran"]
    readable = stand_in.reads[-1]
    assert readable is not None, "the whole host would be bound"
    for kept in (tmp_path / "runs", server_data, Path.home(), Path("/etc/passwd")):
        assert not any(kept.is_relative_to(path) for path in readable), kept


@pytest.mark.parametrize("how", ["named by the environment", "the working directory"])
def test_a_server_file_the_command_would_have_to_see_refuses_the_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    stand_in = _standin_sandbox.install(monkeypatch)
    library = Path(sys.prefix) / "lib"
    if how == "the working directory":
        monkeypatch.chdir(library)
    else:
        monkeypatch.setenv("NOVAFABRIC_EXPERIMENTS_DIR", str(library / "nova-experiments"))
    _set_command(tmp_path, "print('ran')")

    replay_id, store = _admin_mocked(tmp_path)

    report = _report(store, replay_id)
    assert report["status"] == "aborted", report
    error = report["error"]
    assert (error["type"], error["check"]) == ("HermeticUnavailable", "readable-path")
    assert "Nothing was run" in error["message"]
    assert str(library) not in error["message"], "server paths are not told to the caller"
    assert stand_in.calls == []


def test_a_server_replay_does_not_get_the_server_s_standard_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _standin_sandbox.install(monkeypatch)
    _set_command(tmp_path, "import sys; print('stdin', repr(sys.stdin.read()))")
    read_end, write_end = os.pipe()
    os.write(write_end, b"typed at the server")
    os.close(write_end)
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        replay_id, store = _admin_mocked(tmp_path)
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(read_end)

    assert _printed(tmp_path, _report(store, replay_id)) == ["stdin ''"]


@pytest.fixture
def linked_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A temporary directory reached through a link, which the sandbox does not have."""
    (tmp_path / "real-tmp").mkdir()
    (tmp_path / "tmp-link").symlink_to(tmp_path / "real-tmp")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp-link"))


def test_the_job_s_directory_is_named_by_the_path_the_sandbox_holds(
    tmp_path: Path, linked_tmp: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    stand_in = _standin_sandbox.install(monkeypatch)
    _set_command(tmp_path, "print('ran')")

    _admin_mocked(tmp_path)

    writable, cwd = stand_in.calls[-1]
    assert cwd == writable[0]


@needs_bwrap
def test_a_linked_temporary_directory_does_not_stop_the_replay(
    tmp_path: Path, linked_tmp: None
) -> None:
    _set_command(tmp_path, "print('ran')")

    replay_id, store = _admin_mocked(tmp_path)

    report = _report(store, replay_id)
    assert report["status"] == "success", report


#: Marks every value the server holds that the command must not see.
_SECRET = "server-only-value"

_SERVER_SECRETS = (
    "AWS_SECRET_ACCESS_KEY", "OPENAI_API_KEY", "DATABASE_URL", "PGPASSWORD",
    "NOVAFABRIC_SERVER_POSTGRES_DSN_COPY", "SOME_SIGNING_TOKEN", "HTTPS_PROXY",
)

#: The names a server replay's command may find. ``PWD`` is bubblewrap's, and Python
#: itself sets ``LC_CTYPE`` in a C locale.
_MAY_HAVE = frozenset({
    "PATH", "LANG", "LANGUAGE", "LC_ALL", "LC_COLLATE", "LC_CTYPE", "LC_MESSAGES",
    "LC_MONETARY", "LC_NUMERIC", "LC_TIME", "TZ", "LD_LIBRARY_PATH", "PYTHONPATH",
    "PYTHONUSERBASE", "HOME", "PWD",
    # Set by the replay engine itself, always to "1": no release check during a replay.
    "PYDANTIC_AI_NO_VERSION_CHECK",
})

_ENVIRONMENT = """
import json, os, subprocess, sys
child = "import json, os; print(json.dumps(dict(os.environ)))"
out = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True).stdout
print(json.dumps({"own": dict(os.environ), "child": json.loads(out), "cwd": os.getcwd()}))
"""

#: Every process the command can see, the sandbox's own included.
_PROCESSES = """
import glob
seen = 0
for path in glob.glob("/proc/[0-9]*/environ"):
    try:
        seen += open(path, "rb").read().count(b"server-only-value")
    except OSError:
        pass
print(seen)
"""


@pytest.fixture
def server_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _SERVER_SECRETS:
        monkeypatch.setenv(name, _SECRET)
    monkeypatch.setenv("TZ", "UTC")
    # What a capsule says about its environment chooses nothing.
    (tmp_path / "runs" / RUN_ID / "env.lock").write_text(yaml.safe_dump({
        "runtime_env": {"allow_list": ["*"], "recorded": dict.fromkeys(_SERVER_SECRETS, "")},
    }))


def _assert_only_the_listed_variables(seen: dict[str, Any]) -> None:
    for who in ("own", "child"):
        env = seen[who]
        assert _SECRET not in json.dumps(env), sorted(env)
        extra = {n for n in env if not n.startswith("NOVAFABRIC_REPLAY_")} - _MAY_HAVE
        assert not extra, f"{who}: {sorted(extra)}"
        assert env["TZ"] == "UTC" and env["PATH"] == os.environ["PATH"]
        assert env["HOME"] == seen["cwd"], "the home directory is the job's own"
        assert env.get("PYDANTIC_AI_NO_VERSION_CHECK", "1") == "1"


def _environment_seen(tmp_path: Path) -> dict[str, Any]:
    _set_command(tmp_path, _ENVIRONMENT)
    replay_id, store = _admin_mocked(
        tmp_path, env={"OPENAI_API_KEY": "asked"}, env_passthrough=list(_SERVER_SECRETS)
    )
    report = _report(store, replay_id)
    assert report["status"] == "success", report
    seen: dict[str, Any] = json.loads(_printed(tmp_path, report)[-1])
    return seen


def test_the_server_gives_its_sandbox_only_the_listed_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server_secrets: None
) -> None:
    """With the stand-in: what the engine passes, not what a sandbox shows."""
    _standin_sandbox.install(monkeypatch)

    _assert_only_the_listed_variables(_environment_seen(tmp_path))


@needs_bwrap
def test_in_bubblewrap_the_command_gets_none_of_the_server_s_environment(
    tmp_path: Path, server_secrets: None
) -> None:
    _assert_only_the_listed_variables(_environment_seen(tmp_path))


@needs_bwrap
def test_in_bubblewrap_no_visible_process_holds_the_server_s_environment(
    tmp_path: Path, server_secrets: None
) -> None:
    _set_command(tmp_path, _PROCESSES)

    replay_id, store = _admin_mocked(tmp_path)

    assert _printed(tmp_path, _report(store, replay_id)) == ["0"]


_ASK = """
import openai
client = openai.OpenAI(api_key="sk-test-not-a-key", base_url="{url}", max_retries=0)
reply = client.chat.completions.create(
    model="gpt-test", messages=[{{"role": "user", "content": "hi"}}])
print("answer", reply.choices[0].message.content)
"""


class _Model(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 -- http.server API
        self.rfile.read(int(self.headers.get("content-length", 0)))
        body = json.dumps({
            "id": "chatcmpl-1", "object": "chat.completion", "created": 0, "model": "gpt-test",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "recorded-answer"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_a: object) -> None:
        pass


@needs_bwrap
def test_in_bubblewrap_a_recorded_model_call_is_still_served(tmp_path: Path) -> None:
    """The variables the replay sets for itself are enough to serve from the capsule."""
    pytest.importorskip("openai")
    model = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    code = _ASK.format(url=f"http://127.0.0.1:{model.server_address[1]}/v1")
    captured = tmp_path / "captured"
    try:
        result = CliRunner().invoke(
            cli_app, ["capture", "--output-dir", str(captured), sys.executable, "-c", code]
        )
    finally:
        model.shutdown()  # only the capsule can answer now
        model.server_close()
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in captured.iterdir() if (p / "capsule.yaml").exists()]
    shutil.copytree(capsule, tmp_path / "runs" / capsule.name)

    replay_id, store = _admin_mocked(tmp_path, run_id=capsule.name)

    report = _report(store, replay_id)
    assert report["status"] == "success", report
    assert report["model_calls_mocked"] == 1
    assert _printed(tmp_path, report) == ["answer recorded-answer"]


#: Leaves a project lock file in its own directory that leads to a server file.
_LOCKFILE = """
import os
os.symlink({secret!r}, "uv.lock")
print("ran")
"""


def test_the_replay_capsule_s_env_lock_describes_the_command_not_the_server(
    tmp_path: Path, server_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _standin_sandbox.install(monkeypatch)
    for name in ("USER", "SHELL", "VIRTUAL_ENV", "LC_SERVER_ONLY",
                 "NOVAFABRIC_INFERENCE_ENGINE", "SERVER_API_TOKEN"):
        monkeypatch.setenv(name, f"/server-only/{name.lower()}")
    server_home = tmp_path / "server-only-home"
    monkeypatch.setenv("HOME", str(server_home))
    monkeypatch.setenv("TZ", "UTC")
    # The server's own project lock file, and one the command points at a server file.
    (server_data / "uv.lock").write_text("the server's own")
    secret = tmp_path / "server-secret"
    secret.write_text("pin=4821\n")
    _set_command(tmp_path, _LOCKFILE.format(secret=str(secret)))

    replay_id, store = _admin_mocked(tmp_path)

    report = _report(store, replay_id)
    assert _printed(tmp_path, report) == ["ran"]
    capsule = tmp_path / "runs" / report["replay_id"]
    lock = yaml.safe_load((capsule / "env.lock").read_text())
    runtime = lock["runtime_env"]
    assert set(runtime["recorded"]) <= _MAY_HAVE, sorted(runtime["recorded"])
    assert runtime["recorded"]["PATH"] == os.environ["PATH"]
    assert "nf_server_replay_" in runtime["recorded"]["HOME"], "the command's own HOME"
    assert (runtime["dropped_count"], runtime["dropped_keys_hashed"]) == (0, [])
    assert "inference" not in lock["hardware"]
    python = lock["python"]
    assert (python["lock_file_kind"], python["lock_file_hash"]) == ("none", None)
    written = b"".join(p.read_bytes() for p in capsule.rglob("*") if p.is_file())
    assert b"server-only" not in written
    assert hashlib.sha256(secret.read_bytes()).hexdigest().encode() not in written


@pytest.mark.parametrize("recorded", [b"pin=4821\n", None])
def test_the_server_does_not_look_into_a_program_the_command_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded: bytes | None
) -> None:
    _standin_sandbox.install(monkeypatch)
    secret = tmp_path / "server-data" / "secret"
    secret.parent.mkdir()
    if recorded is not None:
        secret.write_bytes(recorded)
    manifest_path = tmp_path / "runs" / RUN_ID / "capsule.yaml"
    manifest = yaml.safe_load(manifest_path.read_text())
    manifest["command"] = [str(secret)]
    manifest_path.write_text(yaml.safe_dump(manifest))
    opened: list[str] = []
    real_open = builtins.open

    def spy(path: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy)

    replay_id, store = _admin_mocked(tmp_path)

    job = store.get(replay_id)
    assert job.result is not None
    assert str(secret) not in opened
    assert "could not be read" in json.dumps(job.result["report"])
