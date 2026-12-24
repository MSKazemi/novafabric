"""A capsule's recorded working directory never becomes writable by itself.

An adapter capsule records the directory its process started in, and a re-run starts
there. Under ``--hermetic`` the working directory is writable, so that value -- which
comes from the capsule -- would choose what the command may write. It is accepted only
when the replay is run from that directory; a replay given its own working directory
(the server) never uses it.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import _standin_sandbox
import pytest
import yaml

from novafabric.replay import ReplayEngine, ReplayFlags, _engine, _hermetic

_PROGRAM = "open('written', 'w').close()\n"


class _Unsandboxed:
    """Stands in for a preflighted backend, so these tests need none on the host."""

    mechanism = "test"

    def label(self) -> str:
        return "test backend"

    def wrap(self, command, *, writable, cwd, sources=None):  # type: ignore[no-untyped-def]
        return list(command)

    def environment(self, env, tmp_dir):  # type: ignore[no-untyped-def]
        return dict(env)

    def describe(self, writable=()):  # type: ignore[no-untyped-def]
        return {"enabled": True, "mechanism": self.mechanism}


def _adapter_capsule(tmp_path: Path, recorded: Path) -> Path:
    script = recorded / "agent.py"
    script.write_text(_PROGRAM)
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    manifest = {
        "schema_version": "0.1.0",
        "run_id": "01KTB887AAAAAAAAAAAAAAAAAA",
        "status": "success",
        "exit_code": 0,
        "command": ["@langgraph:demo"],
        "capture_mode": "sdk-decorator",
        "facets": {
            "process_invocation": {
                "schema_version": "0.1.0",
                "argv": [sys.executable, str(script)],
                "entry_kind": "script",
                "entry": "agent.py",
                "entry_file": str(script),
                "entry_sha256": "sha256:" + hashlib.sha256(_PROGRAM.encode()).hexdigest(),
                "cwd": str(recorded),
                "stdin_isatty": False,
                "adapter_run_ordinal": 1,
                "host_modules": [],
            }
        },
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return capsule


@pytest.fixture
def recorded(tmp_path: Path) -> Path:
    path = tmp_path / "recorded"
    path.mkdir()
    return path


@pytest.fixture
def invoking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "invoking"
    path.mkdir()
    monkeypatch.chdir(path)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(_engine, "select_sandbox", lambda _choice: _Unsandboxed())
    return path


@pytest.mark.parametrize("dry_run", [False, True])
def test_hermetic_refuses_a_recorded_directory_the_replay_is_not_run_from(
    tmp_path: Path, recorded: Path, invoking: Path, dry_run: bool
) -> None:
    capsule = _adapter_capsule(tmp_path, recorded)
    flags = ReplayFlags(mode="mocked", hermetic=True, dry_run=dry_run, permissive=True)

    result = ReplayEngine(capsule, flags, base_dir=tmp_path / "replays").run()

    assert result.error is not None, "the recorded directory was granted silently"
    assert result.error["type"] == _hermetic.HermeticUnavailableError.error_type
    assert result.error["check"] == "writable-path"
    assert str(recorded) in result.error["message"]
    assert not (recorded / "written").exists()


def test_hermetic_accepts_the_recorded_directory_when_run_from_it(
    tmp_path: Path, recorded: Path, invoking: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _adapter_capsule(tmp_path, recorded)
    monkeypatch.chdir(recorded)
    flags = ReplayFlags(mode="mocked", hermetic=True, permissive=True)

    result = ReplayEngine(capsule, flags, base_dir=tmp_path / "replays").run()

    assert result.exit_code == 0, result.error
    assert (recorded / "written").exists()


def test_a_replay_with_its_own_directory_does_not_use_the_recorded_one(
    tmp_path: Path, recorded: Path, invoking: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Such a replay takes bubblewrap only: it also limits what the command reads.
    stand_in = _standin_sandbox.StandInBwrap(bwrap="stand-in", version=None)
    monkeypatch.setattr(_engine, "select_sandbox", lambda _choice: stand_in)
    capsule = _adapter_capsule(tmp_path, recorded)
    work = tmp_path / "job"
    work.mkdir()
    flags = ReplayFlags(mode="mocked", hermetic=True, permissive=True)

    result = ReplayEngine(capsule, flags, base_dir=tmp_path / "replays", work_dir=work).run()

    assert result.exit_code == 0, result.error
    assert (work / "written").exists()
    assert not (recorded / "written").exists()
    assert not (invoking / "written").exists()
    assert stand_in.reads[-1] is not None
