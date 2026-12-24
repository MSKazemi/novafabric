"""Tests for examples/airflow-dag. None of them needs Airflow."""

from __future__ import annotations

import ast
import importlib.util
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

EXAMPLE_DIR = Path(__file__).resolve().parent.parent / "examples" / "airflow-dag"
AGENT = str(EXAMPLE_DIR / "agent.py")


def _load() -> ModuleType:
    name = "nova_airflow_example_task"
    spec = importlib.util.spec_from_file_location(name, EXAMPLE_DIR / "nova_task.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolves annotations through it
    spec.loader.exec_module(module)
    return module


nova_task = _load()


def _attempt(**changes: object) -> object:
    fields: dict[str, object] = {
        "dag_id": "d", "dag_run_id": "manual__2026-01-01T00:00:00+00:00",
        "task_id": "t", "map_index": -1, "try_number": 1,
    }
    fields.update(changes)
    return nova_task.Attempt(**fields)


@pytest.fixture
def nova() -> str:
    found = shutil.which("nova")
    if found is None:
        pytest.skip("the nova command is not on PATH")
    return found


def test_dag_file_parses_and_core_never_imports_airflow() -> None:
    ast.parse((EXAMPLE_DIR / "dag.py").read_text(encoding="utf-8"))
    helper = (EXAMPLE_DIR / "nova_task.py").read_text(encoding="utf-8")
    assert "import airflow" not in helper and "from airflow" not in helper


def test_directory_name_separates_attempts_and_holds_no_scheduler_text() -> None:
    hostile = _attempt(dag_id="../../etc", task_id="$(rm -rf /)")
    names = {
        _attempt().directory_name(),
        _attempt(try_number=2).directory_name(),
        _attempt(map_index=0).directory_name(),
        hostile.directory_name(),
    }
    assert len(names) == 4
    assert all(len(n) == 32 and n.isalnum() for n in names)


@pytest.mark.parametrize("extra, expected", [([], 0), (["--fail"], 3)])
def test_capture_keeps_exit_code_and_writes_a_valid_capsule(
    tmp_path: Path, nova: str, extra: list[str], expected: int
) -> None:
    outcome = nova_task.capture(
        [sys.executable, AGENT, *extra], tmp_path, _attempt(), nova=nova
    )
    assert (outcome.exit_code, outcome.evidence) == (expected, nova_task.CAPTURED)
    assert nova_task.check(outcome.capsule_dir, tmp_path, nova=nova) == nova_task.VALID


def test_a_retry_does_not_overwrite_the_earlier_capsule(tmp_path: Path, nova: str) -> None:
    command = [sys.executable, AGENT]
    first = nova_task.capture(command, tmp_path, _attempt(), nova=nova)
    second = nova_task.capture(command, tmp_path, _attempt(), nova=nova)
    assert first.capsule_dir != second.capsule_dir
    assert Path(first.capsule_dir, "capsule.yaml").is_file()


def test_fake_token_is_not_stored_in_the_capsule(
    tmp_path: Path, nova: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "sk-" + "ant-" + "A1b2C3d4" * 5
    monkeypatch.setenv("DEMO_FAKE_TOKEN", token)
    outcome = nova_task.capture(
        [sys.executable, AGENT], tmp_path, _attempt(), nova=nova
    )
    assert outcome.capsule_dir is not None
    for path in Path(outcome.capsule_dir).rglob("*"):
        if path.is_file():
            assert token.encode() not in path.read_bytes(), path.name


def test_shell_characters_are_passed_as_text(
    tmp_path: Path, nova: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    note = "; touch pwned $(touch pwned2) `touch pwned3`"
    outcome = nova_task.capture(
        [sys.executable, AGENT, "--note", note], tmp_path, _attempt(), nova=nova
    )
    assert outcome.exit_code == 0
    assert not list(tmp_path.glob("pwned*"))


@pytest.mark.parametrize("root", [None, "does-not-exist"])
def test_unusable_capsule_root_runs_the_command_uncaptured(
    tmp_path: Path, root: str | None
) -> None:
    capsule_root = None if root is None else tmp_path / root
    outcome = nova_task.capture(
        [sys.executable, AGENT, "--fail"], capsule_root, _attempt(), nova=sys.executable
    )
    assert (outcome.exit_code, outcome.evidence) == (3, nova_task.UNAVAILABLE)
    assert outcome.capsule_dir is None
    assert capsule_root is None or not capsule_root.exists()


def test_missing_nova_is_fail_open_for_capture_and_closed_for_the_check(
    tmp_path: Path,
) -> None:
    absent = str(tmp_path / "no-such-nova")
    outcome = nova_task.capture([sys.executable, AGENT], tmp_path, _attempt(), nova=absent)
    assert (outcome.exit_code, outcome.evidence) == (0, nova_task.UNAVAILABLE)
    assert nova_task.check(str(tmp_path), tmp_path, nova=absent) == nova_task.UNAVAILABLE
    assert nova_task.check(outcome.capsule_dir, tmp_path, nova=absent) == nova_task.MISSING


def test_empty_command_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        nova_task.capture([], tmp_path, _attempt())


def test_check_refuses_a_reference_outside_the_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "elsewhere").mkdir()
    outside = f"{root}/../elsewhere"
    assert nova_task.check(outside, root, nova=sys.executable) == nova_task.INVALID


def test_check_reports_missing_and_invalid(tmp_path: Path, nova: str) -> None:
    gone = str(tmp_path / "gone")
    assert nova_task.check(gone, tmp_path, nova=nova) == nova_task.MISSING
    empty = tmp_path / "not-a-capsule"
    empty.mkdir()
    assert nova_task.check(str(empty), tmp_path, nova=nova) == nova_task.INVALID


def test_require_seal_rejects_an_unsealed_capsule(
    tmp_path: Path, nova: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    outcome = nova_task.capture([sys.executable, AGENT], tmp_path, _attempt(), nova=nova)
    state = nova_task.check(outcome.capsule_dir, tmp_path, nova=nova, require_seal=True)
    assert state == nova_task.INVALID


def test_a_timed_out_task_ends_the_agent_and_keeps_its_capsule(
    tmp_path: Path, nova: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "pid"

    class TimedOut(BaseException):
        pass

    class Popen(subprocess.Popen):  # type: ignore[type-arg]
        def wait(self, timeout: float | None = None) -> int:
            if timeout is None:
                deadline = time.monotonic() + 120
                while not (pid_file.exists() and pid_file.read_text()):
                    assert time.monotonic() < deadline, "the agent did not start"
                    time.sleep(0.05)
                raise TimedOut
            return super().wait(timeout)

    monkeypatch.setattr(nova_task.subprocess, "Popen", Popen)
    root = tmp_path / "capsules"
    root.mkdir()
    script = (f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid()));"
              "time.sleep(300)")
    with pytest.raises(TimedOut):
        nova_task.capture([sys.executable, "-c", script], root, _attempt(), nova=nova)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    assert len(list(root.rglob("capsule.yaml"))) == 1
