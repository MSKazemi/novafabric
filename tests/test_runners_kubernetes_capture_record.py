"""The capsule of a Kubernetes run says what was not captured (ADR-0272).

The runner injects no capture hooks into the pod, so ``model_call_count: 0``
there is not "no calls". stderr and ``runner_metadata`` said so; capsule.yaml,
which is the evidence, did not.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import jsonschema
import pytest
import yaml

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.runners import KubernetesRunner


def _capture(tmp_path: Path, *, cp_exit: int = 0, interrupt: bool = False) -> dict[str, Any]:
    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        out = b""
        if argv[1:3] == ["get", "job"]:
            if interrupt:
                raise KeyboardInterrupt
            out = b'{"status": {"succeeded": 1}}'
        elif argv[1:3] == ["get", "pods"]:
            out = b"pod-1"
        code = cp_exit if argv[1] == "cp" else 0
        return subprocess.CompletedProcess(argv, code, out, b"")

    # Only the runner's kubectl calls are faked, not the orchestrator's own.
    client = SimpleNamespace(run=fake, TimeoutExpired=subprocess.TimeoutExpired)
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs", runner=KubernetesRunner())

    def run() -> None:
        orch.run(command=["true"], runner_options={"image": "img", "namespace": "ns"})

    with patch("novafabric.runners._kubernetes.subprocess", client):
        if interrupt:
            with pytest.raises(KeyboardInterrupt):
                run()
        else:
            run()
    [capsule] = (tmp_path / "runs").glob("*/capsule.yaml")
    manifest: dict[str, Any] = yaml.safe_load(capsule.read_text())
    return manifest


def test_successful_job_says_calls_were_not_captured(tmp_path: Path) -> None:
    manifest = _capture(tmp_path)

    schema = Path(__file__).parents[1] / "src/novafabric/schemas/run-capsule.schema.json"
    jsonschema.validate(manifest, json.loads(schema.read_text()))
    assert manifest["status"] == "success"
    assert manifest["model_call_count"] == 0
    assert manifest["metadata"]["wire_capture"] == "unavailable"
    assert "do not mean that no call was made" in manifest["metadata"]["wire_capture_reason"]
    assert "in_pod_capsule_sync" not in manifest["metadata"]


def test_failed_copy_back_is_in_the_record(tmp_path: Path) -> None:
    manifest = _capture(tmp_path, cp_exit=1)

    assert manifest["metadata"]["in_pod_capsule_sync"] == "failed"
    assert manifest["metadata"]["wire_capture"] == "unavailable"


def test_interrupted_job_says_both(tmp_path: Path) -> None:
    manifest = _capture(tmp_path, interrupt=True)

    assert manifest["status"] == "aborted"
    assert manifest["metadata"]["wire_capture"] == "unavailable"
    assert manifest["metadata"]["in_pod_capsule_sync"] == "failed"


def test_a_local_run_is_not_marked_unavailable(tmp_path: Path) -> None:
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", "pass"]
    )
    manifest = yaml.safe_load((result.capsule_dir / "capsule.yaml").read_text())

    assert "wire_capture_reason" not in manifest.get("metadata", {})
    assert "in_pod_capsule_sync" not in manifest.get("metadata", {})
