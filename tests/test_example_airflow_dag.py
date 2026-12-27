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
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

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


def _check(reference: object, root: Path, **changes: object) -> str:
    """The check of the capture task that ``_attempt()`` describes."""
    arguments: dict[str, object] = {
        "dag_id": "d", "dag_run_id": "manual__2026-01-01T00:00:00+00:00",
        "task_id": "t", "map_index": -1,
    }
    arguments.update(changes)
    return str(nova_task.check(reference, root, **arguments))


def _reference(root: Path, attempt: object, **changes: object) -> dict[str, object]:
    """What a capture of *attempt* leaves behind, without running nova."""
    capsule = root / attempt.directory_name() / "0" / "capsule"  # type: ignore[attr-defined]
    capsule.mkdir(parents=True, exist_ok=True)
    outcome = nova_task.Outcome(0, nova_task.CAPTURED, str(capsule), "")
    return {**outcome.reference(attempt), **changes}


@pytest.fixture
def accepts_all(tmp_path: Path) -> str:
    """A stand-in for nova that accepts every capsule."""
    fake = tmp_path / "accepting-nova"
    fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake.chmod(0o755)
    return str(fake)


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
    assert _check(outcome.reference(_attempt()), tmp_path, nova=nova) == nova_task.VALID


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
    written = _reference(tmp_path, _attempt())
    assert _check(written, tmp_path, nova=absent) == nova_task.UNAVAILABLE
    assert _check(outcome.reference(_attempt()), tmp_path, nova=absent) == nova_task.MISSING


def test_a_nova_that_cannot_be_started_runs_the_command_uncaptured(tmp_path: Path) -> None:
    nova = tmp_path / "nova"
    nova.write_text(f"#!{tmp_path}/no-such-python\n", encoding="utf-8")
    nova.chmod(0o755)
    outcome = nova_task.capture([sys.executable, AGENT], tmp_path, _attempt(), nova=str(nova))
    assert (outcome.exit_code, outcome.evidence) == (0, nova_task.UNAVAILABLE)
    assert outcome.capsule_dir is None


def test_empty_command_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        nova_task.capture([], tmp_path, _attempt())


def test_check_refuses_a_reference_outside_the_root(tmp_path: Path, accepts_all: str) -> None:
    root = tmp_path / "root"
    own = _attempt().directory_name()  # type: ignore[attr-defined]
    outside = tmp_path / "elsewhere" / own / "0" / "capsule"
    outside.mkdir(parents=True)
    root.mkdir()
    reference = _reference(
        root, _attempt(), capsule_dir=f"{root}/../elsewhere/{own}/0/capsule"
    )
    assert _check(reference, root, nova=accepts_all) == nova_task.INVALID


@pytest.mark.parametrize("other", [
    {"try_number": 2}, {"map_index": 0}, {"task_id": "u"}, {"dag_id": "e"},
    {"dag_run_id": "manual__2026-01-02T00:00:00+00:00"},
])
def test_check_refuses_the_capsule_of_another_attempt(
    tmp_path: Path, accepts_all: str, other: dict[str, object]
) -> None:
    own = _reference(tmp_path, _attempt())
    foreign = _reference(tmp_path, _attempt(**other))
    assert _check(own, tmp_path, nova=accepts_all) == nova_task.VALID
    # Its own reference, pointing at the other attempt's capsule.
    borrowed = {**own, "capsule_dir": foreign["capsule_dir"]}
    assert _check(borrowed, tmp_path, nova=accepts_all) == nova_task.INVALID
    if "try_number" not in other:  # the other run's or task's whole reference
        assert _check(foreign, tmp_path, nova=accepts_all) == nova_task.INVALID


def test_check_refuses_a_link_to_another_attempts_capsule(
    tmp_path: Path, accepts_all: str
) -> None:
    foreign = _reference(tmp_path, _attempt(try_number=2))
    link = tmp_path / _attempt().directory_name() / "0" / "capsule"  # type: ignore[attr-defined]
    link.parent.mkdir(parents=True)
    link.symlink_to(str(foreign["capsule_dir"]), target_is_directory=True)
    reference = {**foreign, "try_number": 1, "capsule_dir": str(link)}
    assert _check(reference, tmp_path, nova=accepts_all) == nova_task.INVALID


@pytest.mark.parametrize("wrong", [
    {"try_number": None}, {"try_number": "1"}, {"try_number": True}, {"capsule_dir": "a\0b"},
    {"capsule_dir": "."},
])
def test_check_refuses_a_damaged_reference(
    tmp_path: Path, accepts_all: str, wrong: dict[str, object]
) -> None:
    reference = _reference(tmp_path, _attempt(), **wrong)
    assert _check(reference, tmp_path, nova=accepts_all) == nova_task.INVALID


@pytest.mark.parametrize("reference", [None, {}, [], "text", {"capsule_dir": 3}])
def test_check_without_a_capsule_reference_is_missing(
    tmp_path: Path, accepts_all: str, reference: object
) -> None:
    assert _check(reference, tmp_path, nova=accepts_all) == nova_task.MISSING


def test_limit_a_capsule_copied_into_this_attempts_directory_passes(
    tmp_path: Path, accepts_all: str
) -> None:
    """The README names this limit: the directory is the only link to the attempt."""
    own = _reference(tmp_path, _attempt())
    foreign = _reference(tmp_path, _attempt(try_number=2))
    shutil.rmtree(str(own["capsule_dir"]))
    shutil.copytree(str(foreign["capsule_dir"]), str(own["capsule_dir"]))
    assert _check(own, tmp_path, nova=accepts_all) == nova_task.VALID


def test_the_dag_checks_the_capsule_of_its_own_run_and_task(
    tmp_path: Path, accepts_all: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Runs the two task functions of dag.py with a stand-in for Airflow."""

    def task(function: object = None, **_: object) -> object:
        if function is None:
            return lambda f: task(f)
        return MagicMock(function=function)

    ti = SimpleNamespace(dag_id="d", run_id="r", task_id="capture_x", map_index=-1,
                         try_number=2, xcoms={})
    ti.xcom_push = lambda key, value: ti.xcoms.update({(ti.task_id, key): value})
    ti.xcom_pull = lambda task_ids, key: ti.xcoms.get((task_ids, key))
    sdk = SimpleNamespace(DAG=MagicMock(), task=task, get_current_context=lambda: {"ti": ti})
    empty = SimpleNamespace(EmptyOperator=MagicMock())
    for name, module in {
        "airflow": MagicMock(), "airflow.sdk": sdk, "airflow.providers": MagicMock(),
        "airflow.providers.standard": MagicMock(),
        "airflow.providers.standard.operators": MagicMock(),
        "airflow.providers.standard.operators.empty": empty, "nova_task": nova_task,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("nova_airflow_example_dag",
                                                  EXAMPLE_DIR / "dag.py")
    assert spec is not None and spec.loader is not None
    dag = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dag)

    root = tmp_path / "capsules"
    root.mkdir()
    monkeypatch.setenv("NOVA_DEMO_CAPSULE_ROOT", str(root))
    monkeypatch.setenv("NOVA_DEMO_NOVA", accepts_all)
    monkeypatch.delenv("NOVA_DEMO_REQUIRE_SEAL", raising=False)
    monkeypatch.delenv("NOVA_DEMO_CA_BUNDLE", raising=False)

    def captured(argv: list[str]) -> int:
        capsule = Path(argv[argv.index("--output-dir") + 1]) / "capsule"
        capsule.mkdir()
        (capsule / "capsule.yaml").touch()
        return 0

    monkeypatch.setattr(nova_task, "_run_quiet", captured)
    dag.capture_agent.function([])
    ti.task_id = "capture_y"
    dag.capture_agent.function([])

    ti.task_id, ti.try_number = "validate_x", 1
    assert dag.validate_capsule.function("capture_x") == nova_task.VALID
    monkeypatch.setenv("NOVA_DEMO_CA_BUNDLE", "")
    with pytest.raises(RuntimeError, match="evidence gate: UNAVAILABLE"):
        dag.validate_capsule.function("capture_x")
    monkeypatch.delenv("NOVA_DEMO_CA_BUNDLE")
    ti.xcoms["capture_x", "evidence"] = ti.xcoms["capture_y", "evidence"]
    with pytest.raises(RuntimeError, match="evidence gate: INVALID"):
        dag.validate_capsule.function("capture_x")


def test_check_reports_missing_and_invalid(tmp_path: Path, nova: str) -> None:
    reference = _reference(tmp_path, _attempt())
    assert _check(reference, tmp_path, nova=nova) == nova_task.INVALID  # an empty directory
    Path(str(reference["capsule_dir"])).rmdir()
    assert _check(reference, tmp_path, nova=nova) == nova_task.MISSING


@pytest.mark.parametrize("require_seal", [True, False])
def test_an_empty_ca_bundle_never_means_any_signer(
    tmp_path: Path, accepts_all: str, require_seal: bool
) -> None:
    reference = _reference(tmp_path, _attempt())
    for ca_bundle, expected in (
        ("", nova_task.UNAVAILABLE), (None, nova_task.VALID), ("/ca.pem", nova_task.VALID),
    ):
        state = _check(reference, tmp_path, nova=accepts_all, require_seal=require_seal,
                       ca_bundle=ca_bundle)
        assert state == expected, ca_bundle


def test_require_seal_rejects_an_unsealed_capsule(
    tmp_path: Path, nova: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    outcome = nova_task.capture([sys.executable, AGENT], tmp_path, _attempt(), nova=nova)
    reference = outcome.reference(_attempt())
    state = _check(reference, tmp_path, nova=nova, require_seal=True)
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


@pytest.mark.parametrize("call", ["is_dir", "iterdir"])
def test_a_capsule_folder_that_cannot_be_read_keeps_the_exit_code_of_one_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    runs: list[list[str]] = []

    def run(argv: list[str]) -> int:
        runs.append(argv)
        return 7

    def stale(_self: Path) -> bool:
        raise OSError(116, "Stale file handle")

    monkeypatch.setattr(nova_task, "_run_quiet", run)
    monkeypatch.setattr(Path, call, stale)
    outcome = nova_task.capture(["agent"], tmp_path, _attempt(), nova=sys.executable)
    assert (outcome.exit_code, outcome.evidence, outcome.capsule_dir) == (
        7, nova_task.UNAVAILABLE, None,
    )
    assert "Stale file handle" in outcome.detail
    assert len(runs) == 1
