"""Tests for integrations/airflow, against a stand-in for the Airflow Task SDK."""

from __future__ import annotations

import importlib
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

SRC = Path(__file__).resolve().parent.parent / "integrations" / "airflow" / "src"
sys.path.insert(0, str(SRC))

import novafabric_airflow  # noqa: E402
from novafabric_airflow import archive, evidence  # noqa: E402

OPERATORS = "novafabric_airflow.operators"
IDENTITY: dict[str, Any] = {
    "dag_id": "d", "dag_run_id": "r", "task_id": "run", "map_index": -1,
}


class _BaseOperator:
    def __init__(self, **kwargs: Any) -> None:
        self.task_id = kwargs.get("task_id")


class _TaskInstance(SimpleNamespace):
    def __init__(self, task_id: str, store: dict[str, Any]) -> None:
        super().__init__(
            dag_id="d", run_id="r", task_id=task_id, map_index=-1, try_number=1
        )
        self.store = store

    def xcom_push(self, key: str, value: Any) -> None:
        self.store[key] = value

    def xcom_pull(self, task_ids: str, key: str, map_indexes: int) -> Any:
        return self.store.get(key)


@pytest.fixture(autouse=True)
def _durable_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    """The temporary directory may itself be on tmpfs or in a container."""
    monkeypatch.setattr(archive, "_file_system", lambda _path: "ext4")


def _forget_operators() -> None:
    sys.modules.pop(OPERATORS, None)
    vars(novafabric_airflow).pop("operators", None)


@pytest.fixture
def operators(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    sdk = ModuleType("airflow.sdk")
    sdk.BaseOperator = _BaseOperator  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "airflow", ModuleType("airflow"))
    monkeypatch.setitem(sys.modules, "airflow.sdk", sdk)
    _forget_operators()
    yield importlib.import_module(OPERATORS)
    _forget_operators()


def _nova() -> str:
    found = shutil.which("nova")
    if found is None:
        pytest.skip("the nova command is not on PATH")
    return found


def test_without_airflow_the_package_imports_and_operators_explain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "airflow.sdk", None)
    _forget_operators()
    assert novafabric_airflow.get_provider_info()["package-name"] == "novafabric-airflow"
    with pytest.raises(ImportError, match="needs Airflow 3"):
        novafabric_airflow.NovaCaptureOperator  # noqa: B018


def test_a_task_sdk_without_the_expected_names_is_explained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "airflow", ModuleType("airflow"))
    monkeypatch.setitem(sys.modules, "airflow.sdk", ModuleType("airflow.sdk"))
    _forget_operators()
    with pytest.raises(ImportError, match="needs Airflow 3"):
        novafabric_airflow.NovaCaptureOperator  # noqa: B018
    _forget_operators()


def test_command_must_be_a_list_and_is_not_templated(operators: ModuleType) -> None:
    with pytest.raises(TypeError):
        operators.NovaCaptureOperator(task_id="run", command="a b", capsule_root="/x")
    with pytest.raises(ValueError):
        operators.NovaCaptureOperator(task_id="run", command=[], capsule_root="/x")
    assert tuple(operators.NovaCaptureOperator.template_fields) == ("arguments",)


@pytest.mark.parametrize("arguments", ["--a; rm x", [1], None])
def test_bad_rendered_arguments_are_refused(operators: ModuleType, arguments: Any) -> None:
    op = operators.NovaCaptureOperator(
        task_id="run", command=["true"], arguments=arguments, capsule_root="/x"
    )
    with pytest.raises(TypeError):
        op.execute({"ti": _TaskInstance("run", {})})


def test_failed_command_raises_after_pushing_the_reference(
    operators: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        evidence, "capture",
        lambda *a, **k: evidence.Outcome(7, evidence.CAPTURED, "/c", ""),
    )
    store: dict[str, Any] = {}
    op = operators.NovaCaptureOperator(task_id="run", command=["x"], capsule_root="/x")
    with pytest.raises(operators.WorkloadFailedError, match="status 7"):
        op.execute({"ti": _TaskInstance("run", store)})
    assert store[operators.XCOM_KEY]["capsule_dir"] == "/c"


@pytest.mark.parametrize("store_exists", [True, False])
def test_receipt_is_written_and_its_failure_does_not_fail_the_task(
    operators: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    store_exists: bool,
) -> None:
    capsule = tmp_path / "capsules" / "01MAHV03GR9WB4G9YZR1YXFRFF"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: x\n", encoding="utf-8")
    store = tmp_path / "receipts"
    if store_exists:
        store.mkdir()
    monkeypatch.setattr(
        evidence, "capture",
        lambda *a, **k: evidence.Outcome(0, evidence.CAPTURED, str(capsule), ""),
    )
    op = operators.NovaCaptureOperator(
        task_id="run", command=["x"], capsule_root=str(capsule.parent),
        receipt_root=str(store),
    )
    assert op.execute({"ti": _TaskInstance("run", {})})["exit_code"] == 0
    assert len(list(store.rglob("*.json"))) == int(store_exists)


def test_capture_then_verify(operators: ModuleType, tmp_path: Path) -> None:
    nova = _nova()
    store: dict[str, Any] = {}
    capture = operators.NovaCaptureOperator(
        task_id="run", command=[sys.executable, "-c", "print('ok')"],
        capsule_root=str(tmp_path), nova_executable=nova,
    )
    capture.execute({"ti": _TaskInstance("run", store)})
    verify = operators.NovaVerifyOperator(
        task_id="check", capture_task_id="run",
        capsule_root=str(tmp_path), nova_executable=nova,
    )
    result = verify.execute({"ti": _TaskInstance("check", store)})
    assert result["state"] == evidence.VALID and result["seal_checked"] is False
    # The real `nova validate` does not write into the capsule it checked.
    assert result["archive"] == "ARCHIVED"

    Path(result["capsule_dir"], "capsule.yaml").write_text("{not yaml", encoding="utf-8")
    with pytest.raises(operators.EvidenceGateError, match=evidence.INVALID):
        verify.execute({"ti": _TaskInstance("check", store)})


def _capture_and_verify(
    operators: ModuleType, root: Path, monkeypatch: pytest.MonkeyPatch,
    exit_code: int, *, require_archived: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Capture (stubbed), then verify with the structure check stubbed ``VALID``."""
    capsule = root / "01MAHV03GR9WB4G9YZR1YXFRFF"
    capsule.mkdir(exist_ok=True)
    (capsule / "capsule.yaml").write_text("run_id: x\n", encoding="utf-8")
    monkeypatch.setattr(
        evidence, "capture",
        lambda *a, **k: evidence.Outcome(exit_code, evidence.CAPTURED, str(capsule), ""),
    )
    monkeypatch.setattr(evidence, "check", lambda *a, **k: evidence.VALID)
    store: dict[str, Any] = {}
    op = operators.NovaCaptureOperator(
        task_id="run", command=["x"], capsule_root=str(root)
    )
    if exit_code:
        with pytest.raises(operators.WorkloadFailedError):
            op.execute({"ti": _TaskInstance("run", store)})
    else:
        op.execute({"ti": _TaskInstance("run", store)})
    verify = operators.NovaVerifyOperator(
        task_id="check", capture_task_id="run", capsule_root=str(root),
        require_archived=require_archived,
    )
    result = verify.execute({"ti": _TaskInstance("check", store)})
    return store[operators.XCOM_KEY], result


@pytest.mark.parametrize(
    "exit_code, state", [(0, "ARCHIVED"), (7, "ARCHIVED"), (-9, "UNKNOWN")]
)
def test_archive_state_is_separate_from_the_command_result(
    operators: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    exit_code: int, state: str,
) -> None:
    reference, result = _capture_and_verify(operators, tmp_path, monkeypatch, exit_code)
    assert reference["exit_code"] == exit_code
    assert reference["archive"] == result["archive"] == state


def test_require_archived_fails_closed_on_unknown(
    operators: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _capture_and_verify(operators, tmp_path, monkeypatch, 0, require_archived=True)
    with pytest.raises(operators.EvidenceGateError, match="archive UNKNOWN"):
        _capture_and_verify(operators, tmp_path, monkeypatch, -9, require_archived=True)


def test_verify_without_a_reference_fails_closed(
    operators: ModuleType, tmp_path: Path
) -> None:
    verify = operators.NovaVerifyOperator(
        task_id="check", capture_task_id="run", capsule_root=str(tmp_path)
    )
    with pytest.raises(operators.EvidenceGateError, match=evidence.MISSING):
        verify.execute({"ti": _TaskInstance("check", {})})


def test_ca_bundle_without_require_seal_is_refused(operators: ModuleType) -> None:
    with pytest.raises(ValueError):
        operators.NovaVerifyOperator(
            task_id="c", capture_task_id="run", capsule_root="/x", ca_bundle="/ca.pem"
        )


@pytest.mark.parametrize(
    "key, value",
    [("dag_id", "other"), ("dag_run_id", "old"), ("task_id", "x"), ("map_index", 2)],
)
def test_reference_from_elsewhere_is_a_mismatch(
    tmp_path: Path, key: str, value: Any
) -> None:
    reference = {**IDENTITY, "capsule_dir": str(tmp_path), key: value}
    assert evidence.check(reference, str(tmp_path), **IDENTITY) == evidence.MISMATCH


def test_reference_outside_the_root_is_invalid(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    reference = {**IDENTITY, "capsule_dir": f"{root}/../elsewhere"}
    assert evidence.check(reference, str(root), **IDENTITY) == evidence.INVALID


def test_missing_nova_runs_the_command_uncaptured(tmp_path: Path) -> None:
    outcome = evidence.capture(
        [sys.executable, "-c", "raise SystemExit(4)"],
        str(tmp_path),
        evidence.Attempt("d", "r", "run", -1, 1),
        nova=str(tmp_path / "no-nova"),
    )
    assert (outcome.exit_code, outcome.evidence) == (4, evidence.UNAVAILABLE)
    assert list(tmp_path.iterdir()) == []


def test_unusable_root_is_not_created(tmp_path: Path) -> None:
    root = tmp_path / "gone"
    outcome = evidence.capture(
        [sys.executable, "-c", "pass"], str(root),
        evidence.Attempt("d", "r", "run", -1, 1), nova=sys.executable,
    )
    assert outcome.evidence == evidence.UNAVAILABLE and not root.exists()


def test_require_seal_rejects_an_unsealed_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nova = _nova()
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    attempt = evidence.Attempt("d", "r", "run", -1, 1)
    outcome = evidence.capture(
        [sys.executable, "-c", "pass"], str(tmp_path), attempt, nova=nova
    )
    state = evidence.check(
        outcome.reference(attempt), str(tmp_path), **IDENTITY,
        nova=nova, require_seal=True,
    )
    assert state == evidence.INVALID


def test_reference_to_another_attempts_capsule_is_invalid(tmp_path: Path) -> None:
    nova = _nova()
    mine = evidence.Attempt("d", "r", "run", -1, 2)
    theirs = evidence.Attempt("d", "old", "run", -1, 1)
    command = [sys.executable, "-c", "pass"]
    own = evidence.capture(command, str(tmp_path), mine, nova=nova).reference(mine)
    other = evidence.capture(command, str(tmp_path), theirs, nova=nova)
    assert evidence.check(own, str(tmp_path), **IDENTITY, nova=nova) == evidence.VALID

    borrowed = {**own, "capsule_dir": other.capsule_dir}
    stale_try = {**own, "try_number": 1}
    for forged in (borrowed, stale_try):
        state = evidence.check(forged, str(tmp_path), **IDENTITY, nova=nova)
        assert state == evidence.INVALID


def test_empty_ca_bundle_never_means_any_signer(
    operators: ModuleType, tmp_path: Path
) -> None:
    for require_seal in (True, False):
        with pytest.raises(ValueError):
            operators.NovaVerifyOperator(
                task_id="c", capture_task_id="run", capsule_root="/x",
                require_seal=require_seal, ca_bundle="",
            )
    attempt = evidence.Attempt("d", "r", "run", -1, 1)
    capsule = tmp_path / attempt.directory_name() / "u" / "c"
    capsule.mkdir(parents=True)
    reference = {**IDENTITY, "try_number": 1, "capsule_dir": str(capsule)}
    state = evidence.check(
        reference, str(tmp_path), **IDENTITY,
        nova=sys.executable, require_seal=True, ca_bundle="",
    )
    assert state == evidence.UNAVAILABLE


class _TaskTimeout(BaseException):
    """Airflow raises its execution timeout inside ``execute``, from a signal handler."""


def _agent(pid_file: Path, *, ignore_sigterm: bool = False) -> list[str]:
    ignore = "signal.signal(signal.SIGTERM, signal.SIG_IGN);" if ignore_sigterm else ""
    return [sys.executable, "-c",
            f"import os, signal, time; {ignore}"
            f"p = {str(pid_file)!r}; open(p + '.new', 'w').write(str(os.getpid()));"
            "os.replace(p + '.new', p); time.sleep(300)"]


def _started(pid_file: Path) -> int:
    deadline = time.monotonic() + 120
    while not pid_file.exists():
        assert time.monotonic() < deadline, "the agent did not start"
        time.sleep(0.05)
    return int(pid_file.read_text())


def _is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _time_out_once_started(monkeypatch: pytest.MonkeyPatch, pid_file: Path) -> None:
    wait = evidence.Stopper._wait

    def interrupted(self: evidence.Stopper, timeout: float | None) -> bool:
        if timeout is None:
            _started(pid_file)
            raise _TaskTimeout
        return wait(self, timeout)

    monkeypatch.setattr(evidence.Stopper, "_wait", interrupted)


@pytest.mark.parametrize("how", ["timeout", "killed"])
def test_an_interrupted_task_ends_the_agent_and_keeps_its_capsule(
    operators: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, how: str
) -> None:
    nova = _nova()
    root, receipt_root = tmp_path / "capsules", tmp_path / "receipts"
    root.mkdir()
    receipt_root.mkdir()
    pid_file = tmp_path / "pid"
    op = operators.NovaCaptureOperator(
        task_id="run", command=_agent(pid_file), capsule_root=str(root),
        receipt_root=str(receipt_root), nova_executable=nova,
    )
    store: dict[str, Any] = {}
    if how == "timeout":
        _time_out_once_started(monkeypatch, pid_file)
        with pytest.raises(_TaskTimeout):
            op.execute({"ti": _TaskInstance("run", store)})
        op.on_kill()  # Airflow also calls it after a timeout
    else:
        def kill() -> None:
            _started(pid_file)
            op.on_kill()
            op.on_kill()  # a repeated kill must not cut the capsule short

        threading.Thread(target=kill, daemon=True).start()
        with pytest.raises(operators.WorkloadFailedError):
            op.execute({"ti": _TaskInstance("run", store)})

    assert not _is_running(_started(pid_file))
    reference = store[operators.XCOM_KEY]
    assert reference["evidence"] == evidence.CAPTURED and reference["exit_code"] > 0
    assert reference["archive"] == "ARCHIVED"
    assert evidence.check(reference, str(root), **IDENTITY, nova=nova) == evidence.VALID
    assert len(list(receipt_root.rglob("*.json"))) == 1


def test_an_uncaptured_agent_ends_with_its_task_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    attempt = evidence.Attempt("d", "r", "run", -1, 1)
    pid_file = tmp_path / "pid"
    _time_out_once_started(monkeypatch, pid_file)
    monkeypatch.setattr(evidence, "_STOP_GRACE_S", 0.3)
    with pytest.raises(_TaskTimeout):
        evidence.capture(
            _agent(pid_file, ignore_sigterm=True), str(tmp_path), attempt,
            nova=str(tmp_path / "no-nova"),
        )
    assert not _is_running(_started(pid_file))


def test_a_task_killed_before_the_command_starts_runs_nothing(tmp_path: Path) -> None:
    stopper = evidence.Stopper()
    stopper.stop()
    marker = tmp_path / "ran"
    status = stopper.run([sys.executable, "-c", f"open({str(marker)!r}, 'w')"])
    assert status == -signal.SIGTERM and not marker.exists()


LIVE = SRC.parent / "live"


def _live_check(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(LIVE / "check.py"), *arguments],
        capture_output=True, text=True, check=False, timeout=60,
    )


def test_live_check_never_clears_a_folder_it_did_not_make(tmp_path: Path) -> None:
    kept = tmp_path / "evidence"
    kept.mkdir()
    for arguments in ([], ["--reuse"]):
        assert _live_check("--work", str(tmp_path), *arguments).returncode == 2
    assert kept.is_dir()


def test_live_check_uses_the_airflow_version_of_the_example() -> None:
    pin = (SRC.parents[2] / "examples" / "airflow-dag" / "requirements.txt").read_text("utf-8")
    version = pin.split("apache-airflow==")[1].split()[0]
    assert f'AIRFLOW_VERSION = "{version}"' in (LIVE / "check.py").read_text("utf-8")
    compile((LIVE / "nova_live_dags.py").read_text("utf-8"), "nova_live_dags.py", "exec")
