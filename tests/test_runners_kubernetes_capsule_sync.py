"""A failed or damaged ``kubectl cp`` is reported, not passed off as a synced capsule."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from novafabric._capture_gaps import capsule_capture_gaps
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.runners import KubernetesRunner
from novafabric.runners._types import RunnerJobResult, RunnerJobSpec

COMPLETED_POD = (
    b"error: cannot exec into a container in a completed pod; current phase is Succeeded\n"
)


def _run(tmp_path: Path, cp: Any, pods: bytes = b"pod-1") -> RunnerJobResult:
    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[1] == "cp":
            if isinstance(cp, BaseException):
                raise cp
            return subprocess.CompletedProcess(argv, cp[0], b"", cp[1])
        out = b""
        if argv[1:3] == ["get", "job"]:
            out = b'{"status": {"succeeded": 1}}'
        elif argv[1:3] == ["get", "pods"]:
            out = pods
        return subprocess.CompletedProcess(argv, 0, out, b"")

    with patch("subprocess.run", side_effect=fake):
        return KubernetesRunner().run(RunnerJobSpec(
            run_id="01RUN", command=["true"], capsule_dir=tmp_path, env={},
            runner_options={"image": "img", "namespace": "ns"},
        ))


@pytest.mark.parametrize(
    ("cp", "reason"),
    [
        ((1, COMPLETED_POD), "completed pod"),
        ((3, b""), "exit 3"),
        (subprocess.TimeoutExpired("kubectl", 120), "TimeoutExpired"),
        (OSError("no kubectl"), "no kubectl"),
    ],
    ids=["completed-pod", "silent-exit", "timeout", "oserror"],
)
def test_failed_copy_back_is_flagged(tmp_path: Path, cp: Any, reason: str) -> None:
    result = _run(tmp_path, cp)

    assert result.exit_code == 0  # the workload's own outcome stands
    assert result.runner_metadata["capsule_sync"] == "failed"
    assert reason in result.runner_metadata["capsule_sync_error"]
    assert b"[novafabric] WARNING: the in-pod capsule was not copied back" in result.stderr
    assert reason.encode() in result.stderr


def test_missing_pod_is_flagged(tmp_path: Path) -> None:
    result = _run(tmp_path, (0, b""), pods=b"")

    assert result.runner_metadata["capsule_sync"] == "failed"
    assert b"not copied back" in result.stderr


def test_successful_copy_back_is_not_flagged(tmp_path: Path) -> None:
    result = _run(tmp_path, (0, b""))

    assert "capsule_sync" not in result.runner_metadata
    assert b"not copied back" not in result.stderr


def _capture_with_copied(tmp_path: Path, files: dict[str, bytes | None]) -> Path:
    """Capture one Job whose copy back succeeds and brings *files* (None: a directory)."""
    real = subprocess.run

    def fake(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if not str(argv[0]).endswith("kubectl"):
            return real(argv, **kwargs)
        out = b""
        if argv[1] == "cp":
            for name, data in files.items():
                target = Path(argv[3]) / name
                if data is None:
                    target.unlink(missing_ok=True)
                    target.mkdir()
                else:
                    target.write_bytes(data)
        elif argv[1:3] == ["get", "job"]:
            out = b'{"status": {"succeeded": 1}}'
        elif argv[1:3] == ["get", "pods"]:
            out = b"pod-1"
        return subprocess.CompletedProcess(argv, 0, out, b"")

    with patch("subprocess.run", side_effect=fake):
        result = CaptureOrchestrator(base_dir=tmp_path, runner=KubernetesRunner()).run(
            ["true"], runner_options={"image": "img", "namespace": "ns"},
        )
    assert result.exit_code == 0  # the workload's own outcome stands
    return Path(result.capsule_dir)


@pytest.mark.parametrize(
    "files",
    [
        {"model-calls.jsonl": b'{"model_call_id": "01J"}\n{"cut off'},
        {"tool-calls.jsonl": b"\x00\x01 not json\n"},
        {"model-calls.jsonl": b"\xff\xfe\n"},
        {"tool-calls.jsonl": b"null\n"},
        {"model-calls.jsonl": None},
    ],
    ids=["cut-off", "binary", "not-utf8", "not-an-object", "directory"],
)
def test_corrupt_copied_capsule_is_recorded(
    tmp_path: Path, files: dict[str, bytes | None]
) -> None:
    capsule = _capture_with_copied(tmp_path, files)

    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["metadata"]["in_pod_capsule_sync"] == "damaged"
    assert capsule_capture_gaps(capsule)["in_pod_capsule_sync"] == "damaged"
    stderr = (capsule / "outputs" / "stderr.txt").read_text()
    assert "WARNING: the capsule copied back from the pod is damaged" in stderr


def test_readable_copied_capsule_is_not_called_damaged(tmp_path: Path) -> None:
    capsule = _capture_with_copied(
        tmp_path, {"model-calls.jsonl": b'{"model_call_id": "01J"}\n'}
    )

    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert "in_pod_capsule_sync" not in manifest["metadata"]
    assert "damaged" not in (capsule / "outputs" / "stderr.txt").read_text()


def test_streams_past_the_check_limit_are_not_damage(tmp_path: Path) -> None:
    capsule = _capture_with_copied(tmp_path, {f"x{n:03d}.jsonl": b"{}\n" for n in range(70)})

    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert "in_pod_capsule_sync" not in manifest["metadata"]
    assert "damaged" not in (capsule / "outputs" / "stderr.txt").read_text()


def test_a_check_that_fails_is_recorded_and_the_job_is_still_deleted(tmp_path: Path) -> None:
    order: list[str] = []
    real_delete = KubernetesRunner._delete_job

    def delete(self: KubernetesRunner, *args: Any) -> Any:
        order.append("delete")
        return real_delete(self, *args)

    def check(*args: Any, **kwargs: Any) -> str | None:
        order.append("check")
        raise MemoryError

    with (
        patch.object(KubernetesRunner, "_delete_job", delete),
        patch("novafabric.runners._kubernetes.unreadable_record_reason", side_effect=check),
    ):
        capsule = _capture_with_copied(tmp_path, {"model-calls.jsonl": b"{}\n"})

    assert order[:2] == ["delete", "check"]
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["metadata"]["in_pod_capsule_sync"] == "damaged"
    stderr = (capsule / "outputs" / "stderr.txt").read_text()
    assert "could not be checked (MemoryError)" in stderr
