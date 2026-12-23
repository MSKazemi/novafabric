"""Two processes adding to one session must not overwrite each other's member."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from novafabric.session.manifest import (
    SessionNotFoundError,
    load_session,
    new_session,
    save_session,
    session_lock,
)

fcntl = pytest.importorskip("fcntl")


def _capsule(path: Path, run_id: str) -> Path:
    path.mkdir()
    (path / "capsule.yaml").write_text(
        f"run_id: {run_id}\ncreated_at: '2026-01-01T00:00:00Z'\n", encoding="utf-8"
    )
    return path


def test_concurrent_adds_keep_every_member(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    manifest = new_session()
    save_session(manifest, root=root)
    capsules = [_capsule(tmp_path / f"c{i}", f"run-{i}") for i in range(8)]

    # Hold the lock while the processes start, so that all of them are contending.
    with session_lock(manifest.session_id, root=root):
        procs = [
            subprocess.Popen(
                [sys.executable, "-m", "novafabric.cli.main", "session", "add",
                 manifest.session_id, str(capsule), "--session-dir", str(root)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            for capsule in capsules
        ]
        with pytest.raises(subprocess.TimeoutExpired):
            procs[0].wait(timeout=3)
    for proc in procs:
        out, _ = proc.communicate(timeout=120)
        assert proc.returncode == 0, out.decode()

    members = load_session(manifest.session_id, root=root).member_runs
    assert sorted(m.run_id for m in members) == [f"run-{i}" for i in range(8)]
    assert [m.sequence for m in members] == list(range(8))


def test_lock_on_an_unknown_session_creates_nothing(tmp_path: Path) -> None:
    session_id = new_session().session_id
    with session_lock(session_id, root=tmp_path):
        with pytest.raises(SessionNotFoundError):
            load_session(session_id, root=tmp_path)
    assert list(tmp_path.iterdir()) == []
