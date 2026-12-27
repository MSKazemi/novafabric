"""Hold lock files shared between users, and what a lock that cannot be taken says.

Pinned here:

* a new lock file is open to who may write its directory, whatever the umask; one that exists keeps
  its mode;
* where an exclusive lock needs write access (NFS), a delete that may only read the gate
  still runs, and still keeps a hold placement out;
* every refusal names the file and a remedy, and nothing is deleted or placed.
"""

from __future__ import annotations

import errno
import os
import stat
import threading
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.retention import holds
from novafabric.retention.holds import (
    HoldLocations,
    HoldLockError,
    canonical_holds_root,
    deletion_guard,
    place_hold,
)

fcntl = pytest.importorskip("fcntl")

runner = CliRunner()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return h


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def private_umask() -> Any:
    old = os.umask(0o077)
    yield
    os.umask(old)


@pytest.mark.parametrize(("directory", "expected"), [(0o775, 0o660), (0o755, 0o600), (0o777, 0o666), (0o700, 0o600)])
def test_a_new_lock_file_is_open_to_who_may_write_the_directory(
    home: Path, private_umask: None, directory: int, expected: int
) -> None:
    root = canonical_holds_root()
    (root / "prod").mkdir(parents=True)
    root.chmod(directory)
    (root / "prod").chmod(directory)

    place_hold("prod", "litigation", actor="legal")

    for lock in (".delete.lock", ".delete-gate.lock", "prod/.holds.lock"):
        assert _mode(root / lock) == expected, lock


def test_a_lock_file_that_exists_keeps_its_mode(home: Path) -> None:
    root = canonical_holds_root()
    root.mkdir(parents=True)
    root.chmod(0o775)
    lock = root / ".delete.lock"
    lock.touch()
    lock.chmod(0o600)

    with deletion_guard():
        pass

    assert _mode(lock) == 0o600


def _as_on_nfs(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """``flock`` refuses an exclusive lock on a read-only descriptor, as Linux NFS does."""
    real_flock, real_open = fcntl.flock, holds._open_lock
    refused: list[int] = []

    def read_only_gate(path: Path, *, create: bool = True) -> int:
        fd = real_open(path, create=create)
        if path.name != ".delete-gate.lock":
            return fd
        os.close(fd)
        return os.open(path, os.O_RDONLY)

    def flock(fd: Any, operation: int) -> None:
        read_only = isinstance(fd, int) and (
            fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
        )
        if read_only and operation & fcntl.LOCK_EX:
            refused.append(fd)
            raise OSError(errno.EBADF, os.strerror(errno.EBADF))
        real_flock(fd, operation)

    monkeypatch.setattr(holds, "_open_lock", read_only_gate)
    monkeypatch.setattr(fcntl, "flock", flock)
    return refused


def test_a_delete_with_a_read_only_gate_on_nfs_runs(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = _as_on_nfs(monkeypatch)
    entered = False

    with deletion_guard():
        entered = True

    assert entered
    assert refused


def test_a_delete_with_a_read_only_gate_still_keeps_a_placement_out(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place_hold("other", "audit", actor="legal")  # makes the lock files
    real_open = holds._open_lock
    _as_on_nfs(monkeypatch)
    done = threading.Event()

    def _place() -> None:
        place_hold("prod", "litigation", actor="legal")
        done.set()

    with deletion_guard():
        monkeypatch.setattr(holds, "_open_lock", real_open)  # the placer may write
        thread = threading.Thread(target=_place, daemon=True)
        thread.start()
        assert not done.wait(timeout=1.0), "a hold was accepted while a delete ran"
    assert done.wait(timeout=30)


def test_a_placement_that_may_only_read_the_gate_on_nfs_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _as_on_nfs(monkeypatch)

    with pytest.raises(HoldLockError, match="write access") as refused:
        place_hold("prod", "litigation", actor="legal")

    assert refused.value.filename.endswith(".delete-gate.lock")
    assert not holds.read_holds("prod")


@pytest.mark.parametrize(
    ("code", "remedy"),
    [
        (errno.ENOLCK, "lock service"),
        (errno.EDQUOT, "raise the quota"),
        (errno.EIO, "check what is at that path"),
    ],
)
def test_a_lock_the_filesystem_refuses_names_the_file_and_the_remedy(
    home: Path, monkeypatch: pytest.MonkeyPatch, code: int, remedy: str
) -> None:
    def flock(fd: Any, operation: int) -> None:
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(fcntl, "flock", flock)

    with pytest.raises(HoldLockError, match=remedy) as refused:
        with deletion_guard():
            pytest.fail("deleted without a lock")

    assert refused.value.errno == code
    assert ".delete" in refused.value.filename


@pytest.mark.parametrize("name", [".delete.lock", "prod/.holds.lock"])
def test_hold_create_names_a_lock_that_does_not_open(home: Path, name: str) -> None:
    (canonical_holds_root() / name).mkdir(parents=True)

    result = runner.invoke(app, ["hold", "create", "prod", "--reason", "litigation"])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "No hold was placed" in result.output
    assert Path(name).name in result.output
    assert "check what is at that path" in result.output
    assert not holds.read_holds("prod")


def test_hold_release_names_a_lock_that_does_not_open(home: Path) -> None:
    record = place_hold("prod", "litigation", actor="legal")
    lock = record.source.parent / ".holds.lock"
    lock.unlink()
    lock.mkdir()

    result = runner.invoke(app, ["hold", "release", record.hold_id])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "did not finish" in result.output
    assert holds.read_holds("prod")[0].active


def test_the_api_answers_503_without_a_path(
    home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from novafabric.serve.routers.holds import build_holds_router

    (canonical_holds_root() / ".delete.lock").mkdir(parents=True)
    api = FastAPI()
    locations = HoldLocations(tmp_path / "capsules")
    api.include_router(build_holds_router(lambda: "fp", locations=locations))

    res = TestClient(api).post("/api/holds", json={"registry": "prod", "reason": "x"})

    assert res.status_code == 503, res.text
    assert str(home) not in res.text
    assert ".delete.lock" in caplog.text
