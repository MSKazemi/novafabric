"""Tests for integrations/airflow, against a stand-in for the Airflow Task SDK."""

from __future__ import annotations

import importlib
import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

SRC = Path(__file__).resolve().parent.parent / "integrations" / "airflow" / "src"
sys.path.insert(0, str(SRC))

import novafabric_airflow  # noqa: E402
from novafabric_airflow import archive, completeness, evidence, receipts, versions  # noqa: E402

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
    monkeypatch.setattr(archive, "_mount", lambda _path: ("ext4", "/"))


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
        capsule_root=str(tmp_path), nova_executable=nova, durable_capsule_root=True,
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
    exit_code: int, *, require_archived: bool = False, declared: object = True,
    **capture: Any,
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
        task_id="run", command=["x"], capsule_root=str(root),
        durable_capsule_root=declared, **capture,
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


@pytest.mark.parametrize("declared", [False, None, "False", "yes"])
def test_only_an_explicitly_declared_capsule_root_is_archived(
    operators: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, declared: object,
) -> None:
    # Capture and the default check go on; only the gate that asks for it fails.
    reference, result = _capture_and_verify(
        operators, tmp_path, monkeypatch, 0, declared=declared)
    assert (reference["archive"], reference["capsule_digest"]) == ("UNKNOWN", None)
    assert (result["state"], result["archive"]) == (evidence.VALID, "UNKNOWN")
    with pytest.raises(operators.EvidenceGateError, match="archive UNKNOWN"):
        _capture_and_verify(
            operators, tmp_path, monkeypatch, 0, declared=declared, require_archived=True)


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


@pytest.mark.parametrize(
    "listed, state", [(["nfs4", "ext4"], "ARCHIVED"), (("nfs4",), "UNKNOWN")]
)
def test_archive_file_systems_says_where_a_capsule_counts_as_kept(
    operators: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    listed: Any, state: str,
) -> None:
    # The command succeeds either way; only the archive state follows the list.
    reference, result = _capture_and_verify(
        operators, tmp_path, monkeypatch, 0, archive_file_systems=listed
    )
    assert reference["exit_code"] == 0
    assert reference["archive"] == result["archive"] == state


@pytest.mark.parametrize("listed", ["nfs4", [], [""], [4], {"nfs4": 1}])
def test_a_bad_archive_file_systems_is_refused_when_the_dag_is_parsed(
    operators: ModuleType, tmp_path: Path, listed: Any
) -> None:
    with pytest.raises((TypeError, ValueError)):
        operators.NovaCaptureOperator(
            task_id="run", command=["x"], capsule_root=str(tmp_path),
            archive_file_systems=listed,
        )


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


@pytest.mark.parametrize("code", [0, 7])
def test_an_unreadable_capsule_directory_keeps_the_exit_code_of_the_command_that_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, code: int
) -> None:
    runs: list[list[str]] = []

    def run(_self: object, argv: list[str]) -> int:
        runs.append(argv)
        return code

    def stale(_self: Path) -> Iterator[Path]:
        raise OSError(116, "Stale file handle")

    monkeypatch.setattr(evidence.Stopper, "run", run)
    monkeypatch.setattr(Path, "iterdir", stale)
    outcome = evidence.capture(
        ["true"], str(tmp_path), evidence.Attempt("d", "r", "run", -1, 1), nova=sys.executable
    )
    assert (outcome.exit_code, outcome.evidence, outcome.capsule_dir) == (
        code, evidence.UNAVAILABLE, None,
    )
    assert "Stale file handle" in outcome.detail
    assert "evidence not collected" in caplog.text
    assert len(runs) == 1


def test_a_capsule_root_that_cannot_be_looked_at_runs_the_command_uncaptured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def stale(_self: Path) -> bool:
        raise OSError(116, "Stale file handle")

    monkeypatch.setattr(Path, "is_dir", stale)
    outcome = evidence.capture(
        [sys.executable, "-c", "raise SystemExit(7)"], str(tmp_path),
        evidence.Attempt("d", "r", "run", -1, 1), nova=sys.executable,
    )
    assert (outcome.exit_code, outcome.evidence, outcome.capsule_dir) == (
        7, evidence.UNAVAILABLE, None,
    )
    assert "Stale file handle" in outcome.detail
    assert "running uncaptured" in caplog.text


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
        receipt_root=str(receipt_root), nova_executable=nova, durable_capsule_root=True,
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


# -- documented limits: these pin what the README says is not detected ------------


def _seal_home(root: Path, monkeypatch: pytest.MonkeyPatch, nova: str) -> str:
    """A self-made signing key in *root*, used from now on; returns its CA file."""
    root.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    subprocess.run([nova, "seal", "init"], check=True, capture_output=True, timeout=120)
    return str(root / "keys" / "novaseal" / "ca.crt.pem")


def _gate(
    root: Path, store: Path, nova: str, ca_bundle: str | None, state: str = "success"
) -> completeness.Report:
    return completeness.evaluate(
        completeness.Policy(expected=frozenset({("run", -1)}), ca_bundle=ca_bundle),
        [completeness.TaskState("run", -1, 1, state)],
        str(root), str(store), dag_id="d", dag_run_id="r", nova=nova,
    )


def _reasons(report: completeness.Report) -> list[str]:
    return [finding.reason for finding in report.findings]


def test_limit_a_self_made_key_passes_only_without_a_ca_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    nova = _nova()
    accepted = _seal_home(tmp_path / "accepted", monkeypatch, nova)
    self_made = _seal_home(tmp_path / "self-made", monkeypatch, nova)
    root, store = tmp_path / "capsules", tmp_path / "receipts"
    root.mkdir()
    store.mkdir()
    attempt = evidence.Attempt("d", "r", "run", -1, 1)
    outcome = evidence.capture([sys.executable, "-c", "pass"], str(root), attempt, nova=nova)
    assert outcome.capsule_dir is not None
    assert receipts.record(attempt, outcome.capsule_dir, str(root), str(store))

    unpinned = _gate(root, store, nova, None)
    assert (unpinned.verdict, unpinned.seal_checked, unpinned.signer_pinned) == (
        completeness.PASS, True, False)
    assert _gate(root, store, nova, self_made).verdict == completeness.PASS
    pinned = _gate(root, store, nova, accepted)
    assert (pinned.verdict, _reasons(pinned)) == (completeness.FAIL, ["capsule_invalid"])


def test_limit_a_signed_capsule_copied_into_this_trys_directory_passes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The seal does not name the task, so even a pinned signer does not show the copy."""
    nova = _nova()
    ca_bundle = _seal_home(tmp_path / "home", monkeypatch, nova)
    root, store = tmp_path / "capsules", tmp_path / "receipts"
    root.mkdir()
    store.mkdir()
    yesterday = evidence.Attempt("d", "yesterday", "run", -1, 1)
    today = evidence.Attempt("d", "r", "run", -1, 1)
    old = evidence.capture([sys.executable, "-c", "pass"], str(root), yesterday, nova=nova)
    assert old.capsule_dir is not None
    source = Path(old.capsule_dir)

    # A receipt alone is not enough: the capsule is still where the other run left it.
    assert receipts.record(today, str(source), str(root), str(store))
    assert _reasons(_gate(root, store, nova, ca_bundle)) == ["capsule_invalid"]
    shutil.rmtree(store / today.directory_name())

    copy = root / today.directory_name() / "copied" / source.name
    shutil.copytree(source, copy)
    assert receipts.record(today, str(copy), str(root), str(store))
    report = _gate(root, store, nova, ca_bundle)
    assert (report.verdict, report.signer_pinned) == (completeness.PASS, True)
    # An edit of the copy is still found.
    with (copy / "outputs" / "stdout.txt").open("a", encoding="utf-8") as stream:
        stream.write("added")
    assert _reasons(_gate(root, store, nova, ca_bundle)) == ["capsule_changed"]


def test_limit_a_worker_lost_to_sigkill_leaves_no_receipt_and_the_command_runs_on(
    tmp_path: Path,
) -> None:
    nova = _nova()
    root, store = tmp_path / "capsules", tmp_path / "receipts"
    root.mkdir()
    store.mkdir()
    pid_file, returned = tmp_path / "pid", tmp_path / "returned"
    worker = subprocess.Popen([
        sys.executable, "-c",
        "import pathlib, sys\n"
        "source, command, root, store, nova, returned = sys.argv[1:]\n"
        "sys.path.insert(0, source)\n"
        "from novafabric_airflow import evidence, receipts\n"
        "attempt = evidence.Attempt('d', 'r', 'run', -1, 1)\n"
        "done = evidence.capture([sys.executable, '-c', command], root, attempt, nova=nova)\n"
        "receipts.record(attempt, done.capsule_dir, root, store)\n"
        "pathlib.Path(returned).touch()\n",
        str(SRC), _agent(pid_file)[2], str(root), str(store), nova, str(returned),
    ])
    agent = None
    try:
        agent = _started(pid_file)
        capture = int(subprocess.run(
            ["ps", "-o", "ppid=", "-p", str(agent)], check=True, capture_output=True, timeout=30,
        ).stdout)
        worker.kill()
        assert worker.wait(timeout=30) == -signal.SIGKILL
        assert not returned.exists()
        assert _is_running(agent)  # nobody is left to stop it
        for state, verdict, reasons in (
            ("failed", completeness.FAIL, ["missing_capsule"]),
            ("running", completeness.UNKNOWN, ["not_finished"]),
        ):
            report = _gate(root, store, nova, None, state)
            assert (report.verdict, _reasons(report)) == (verdict, reasons)
        assert evidence.check(None, str(root), **IDENTITY, nova=nova) == evidence.MISSING
    finally:
        worker.kill()
        if agent is not None:
            os.kill(agent, signal.SIGKILL)
    # `nova` outlived the worker too, and finishes the capsule. It has no receipt, so the
    # gate does not count it.
    deadline = time.monotonic() + 60
    while _is_running(capture) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert list(root.glob("*/*/*/capsule.yaml"))
    assert _reasons(_gate(root, store, nova, None, "failed")) == ["missing_capsule"]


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


def _overhead() -> ModuleType:
    spec = importlib.util.spec_from_file_location("airflow_overhead", LIVE / "overhead.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_overhead_script_times_captures_that_worked(
    operators: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nova, overhead = _nova(), _overhead()
    (tmp_path / "ok").mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    subprocess.run([nova, "seal", "init"], capture_output=True, check=True, timeout=60)
    ca = str(tmp_path / "home" / "keys" / "novaseal" / "ca.crt.pem")
    report = overhead.measure(nova, sys.executable, ca, tmp_path / "ok", 1, warmup=0)
    assert report["archived_rounds"] == 1
    assert [len(times) for times in report["samples_s"].values()] == [1] * 5
    times = report["times"]
    assert times["capture operator"]["added_median_ms"] == pytest.approx(
        times["capture operator"]["median_ms"] - times["command"]["median_ms"], abs=0.2)

    # A command that ran uncaptured is an error, not a cheap capture.
    (tmp_path / "bad").mkdir()
    with pytest.raises((OSError, operators.EvidenceGateError)):
        overhead.measure(str(tmp_path / "no-nova"), sys.executable, ca, tmp_path / "bad", 1)


def test_the_overhead_script_reports_nearest_rank_and_keeps_a_used_folder(
    tmp_path: Path
) -> None:
    assert _overhead().summary([n / 1000 for n in range(20, 0, -1)]) == {
        "median_ms": 10.5, "p95_ms": 19.0}
    (tmp_path / "kept").touch()
    done = subprocess.run(
        [sys.executable, str(LIVE / "overhead.py"), "--nova", sys.executable,
         "--work", str(tmp_path)], capture_output=True, text=True, check=False, timeout=60)
    assert done.returncode == 2 and "not an empty folder" in done.stderr
    assert [p.name for p in tmp_path.iterdir()] == ["kept"]


def test_live_check_uses_the_versions_that_are_pinned_elsewhere() -> None:
    pin = (SRC.parents[2] / "examples" / "airflow-dag" / "requirements.txt").read_text("utf-8")
    version = pin.split("apache-airflow==")[1].split()[0]
    assert version == versions.TESTED_AIRFLOW  # what the live check installs
    (pin,) = [line for line in (LIVE.parents[1] / "mlflow" / "live" / "check.py")
              .read_text("utf-8").splitlines() if line.startswith("MLFLOW_VERSION = ")]
    assert pin in (LIVE / "check.py").read_text("utf-8").splitlines()
    compile((LIVE / "nova_live_dags.py").read_text("utf-8"), "nova_live_dags.py", "exec")


def test_a_check_accepts_only_its_own_deployment(
    operators: ModuleType, tmp_path: Path
) -> None:
    nova = _nova()
    root = tmp_path / "capsules"
    store: dict[str, Any] = {}
    root.mkdir()
    operators.NovaCaptureOperator(
        task_id="run", command=[sys.executable, "-c", "pass"], capsule_root=str(root),
        nova_executable=nova, deployment="a",
    ).execute({"ti": _TaskInstance("run", store)})
    reference = store[operators.XCOM_KEY]
    assert reference["deployment"] == "a"
    unnamed = {k: v for k, v in reference.items() if k != "deployment"}
    for given, asked, state in (
        (reference, "a", evidence.VALID), (reference, "b", evidence.MISMATCH),
        (reference, None, evidence.UNKNOWN), (unnamed, "a", evidence.UNKNOWN),
        (unnamed, None, evidence.INVALID),  # stripped: the directory is not its own
        ({**reference, "deployment": "b"}, "b", evidence.INVALID),
        ({**reference, "deployment": ""}, "", evidence.UNKNOWN),
    ):
        assert evidence.check(
            given, str(root), **IDENTITY, deployment=asked, nova=nova) == state
    for asked, state in (("b", evidence.MISMATCH), (None, evidence.UNKNOWN)):
        verify = operators.NovaVerifyOperator(
            task_id="check", capture_task_id="run", capsule_root=str(root),
            nova_executable=nova, deployment=asked,
        )
        with pytest.raises(operators.EvidenceGateError, match=state):
            verify.execute({"ti": _TaskInstance("check", store)})


def test_an_unnamed_deployment_leaves_the_reference_as_it_was() -> None:
    attempt = evidence.Attempt("d", "r", "run", -1, 1)
    assert "deployment" not in evidence.Outcome(0, "CAPTURED", "/c", "").reference(attempt)


@pytest.mark.parametrize("deployment", ["", "x" * 251, 1])
def test_a_bad_deployment_name_is_refused_when_the_dag_is_parsed(
    operators: ModuleType, deployment: Any
) -> None:
    with pytest.raises(ValueError):
        operators.NovaCaptureOperator(
            task_id="run", command=["x"], capsule_root="/x", deployment=deployment)
    with pytest.raises(ValueError):
        operators.NovaVerifyOperator(
            task_id="c", capture_task_id="run", capsule_root="/x", deployment=deployment)


@pytest.mark.parametrize("ending", ["exec sleep 300", "exit 3"])
def test_live_check_stops_at_once_when_standalone_does_not_start(
    tmp_path: Path, ending: str
) -> None:
    """`airflow standalone` runs `airflow` from PATH, and goes on when that fails."""
    for name, body in (
        ("nova-venv/bin/nova", "exit 0"),
        ("airflow-venv/bin/airflow",
         f'command -v airflow; echo "Exception in thread Thread-1:" >&2; {ending}'),
    ):
        script = tmp_path / name
        script.parent.mkdir(parents=True)
        script.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        script.chmod(0o755)
    (tmp_path / "mlflow-venv").mkdir()
    done = _live_check("--work", str(tmp_path), "--reuse")
    assert done.returncode == 1
    assert "Exception in thread Thread-1:" in done.stdout
    assert f"{tmp_path}/airflow-venv/bin/airflow" in done.stdout
    assert "no check was run" in done.stdout and "PASS" not in done.stdout


def _position(iteration: Any) -> SimpleNamespace:
    """What Airflow 3.4 gives a task in a loop as ``ti.loop``, as far as it is read."""
    return SimpleNamespace(
        region_id=uuid.UUID("0198c0de-0000-7000-8000-000000000001"),
        trajectory=1, index=iteration)


def test_a_check_in_a_loop_accepts_only_its_own_iteration(
    operators: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(evidence, "_CHECK_TIMEOUT_S", 5)
    store: dict[str, Any] = {}
    seen: list[evidence.Attempt] = []

    def capture(_command: Any, root: str, attempt: evidence.Attempt, **_: Any) -> Any:
        seen.append(attempt)
        capsule = Path(root) / attempt.directory_name() / "u" / "capsule"
        capsule.mkdir(parents=True)
        (capsule / "capsule.yaml").write_text("run_id: capsule\n", encoding="utf-8")
        return evidence.Outcome(0, evidence.CAPTURED, str(capsule), "")

    monkeypatch.setattr(evidence, "capture", capture)

    def ti(task: str, **loop: Any) -> _TaskInstance:
        instance = _TaskInstance(task, store)
        vars(instance).update(loop)
        return instance

    operators.NovaCaptureOperator(
        task_id="run", command=["x"], capsule_root=str(tmp_path),
    ).execute({"ti": ti("run", loop=_position(2))})
    assert seen[0].loop == evidence.Loop("0198c0de-0000-7000-8000-000000000001", 1, 2)
    verify = operators.NovaVerifyOperator(
        task_id="check", capture_task_id="run", capsule_root=str(tmp_path),
        nova_executable=shutil.which("true"),
    )
    assert verify.execute({"ti": ti("check", loop=_position(2))})["state"] == evidence.VALID
    with pytest.raises(operators.EvidenceGateError, match=evidence.MISMATCH):
        verify.execute({"ti": ti("check", loop=_position(1))})
    with pytest.raises(operators.EvidenceGateError, match=evidence.UNKNOWN):
        verify.execute({"ti": ti("check")})


def test_a_loop_position_that_cannot_be_read_is_never_valid(
    operators: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Neither task can say which iteration it is in, so the capsule may be of another."""
    store: dict[str, Any] = {}
    recorded = tmp_path / "receipts"
    recorded.mkdir()

    def capture(_command: Any, root: str, attempt: evidence.Attempt, **_: Any) -> Any:
        capsule = Path(root) / attempt.directory_name() / "u" / "capsule"
        capsule.mkdir(parents=True, exist_ok=True)
        (capsule / "capsule.yaml").write_text("run_id: capsule\n", encoding="utf-8")
        return evidence.Outcome(0, evidence.CAPTURED, str(capsule), "")

    monkeypatch.setattr(evidence, "capture", capture)

    def ti(task: str, loop: Any) -> _TaskInstance:
        instance = _TaskInstance(task, store)
        vars(instance).update(loop=loop)
        return instance

    verify = operators.NovaVerifyOperator(
        task_id="check", capture_task_id="run", capsule_root=str(tmp_path),
        nova_executable=shutil.which("true"),
    )
    broken, inside, outside = _position("2"), _position(2), None
    for captured, checked in ((broken, broken), (broken, outside), (broken, inside),
                              (outside, broken), (inside, broken)):
        # The task itself still succeeds, and its receipt is written without a position.
        operators.NovaCaptureOperator(
            task_id="run", command=["x"], capsule_root=str(tmp_path),
            receipt_root=str(recorded),
        ).execute({"ti": ti("run", captured)})
        with pytest.raises(operators.EvidenceGateError, match=evidence.UNKNOWN):
            verify.execute({"ti": ti("check", checked)})
    assert len(list(recorded.rglob("*.json"))) == 2  # with iteration 2, and without
    assert verify.execute({"ti": ti("check", inside)})["state"] == evidence.VALID


def test_a_strange_loop_position_is_told_apart_and_never_raises() -> None:
    class Broken:
        @property
        def loop(self) -> object:
            raise RuntimeError("no loop context")

    class Older:
        @property
        def loop(self) -> object:
            raise AttributeError("a field is gone")

    assert evidence.loop_of(Broken()) == evidence.UNREADABLE
    assert evidence.loop_of(Older()) == evidence.UNREADABLE
    assert evidence.loop_of(SimpleNamespace()) is None  # before Airflow 3.4
    assert evidence.loop_of(SimpleNamespace(loop=None)) is None
    for position in (3, _position(0), _position("2"), _position(None)):
        assert evidence.loop_of(SimpleNamespace(loop=position)) == evidence.UNREADABLE
