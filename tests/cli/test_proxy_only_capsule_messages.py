"""A proxy on its own writes no ``capsule.yaml``: a refusal must not say a capture was killed."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric._capsule_incomplete import (
    incomplete_capsule_message,
    proxy_only_recorder,
    unredacted_capsule_message,
)
from novafabric.capture import _run_lock
from novafabric.capture.capsule import CapsuleWriter
from novafabric.cli.main import app

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"


def _recorded(tmp_path: Path, method: str | None, *, workload: bool = False) -> Path:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    if workload:
        assert writer.lock_fd is not None
        _run_lock.record_group(writer.lock_fd, os.getpgid(0))
    extensions = {} if method is None else {"io.novafabric.capture_method": method}
    record = {"model_call_id": "a", "extensions": extensions}
    if method == "proxy":
        writer.append_tool_call(record)
    else:
        writer.append_model_call(record)
    writer.release_lock(keep_file=True)  # the process ended
    return writer.capsule_dir


@pytest.mark.parametrize("method, command", [
    ("api-proxy", "nova api-proxy"), ("proxy", "nova mcp-proxy"),
])
def test_a_refusal_names_the_proxy(tmp_path: Path, method: str, command: str) -> None:
    capsule = _recorded(tmp_path, method)

    for said in (
        incomplete_capsule_message("no-manifest", capsule),
        unredacted_capsule_message("nova cost estimate", capsule),
        " ".join(CliRunner().invoke(app, ["validate", str(capsule)]).output.split()),
    ):
        assert f"`{command}`" in said
        assert "killed" not in said


@pytest.mark.parametrize("method, workload", [
    (None, False),  # a hook's record
    ("api-proxy", True),  # a capture whose client called the proxy, stopped
], ids=["hook-record", "capture-with-a-workload"])
def test_a_stopped_capture_keeps_its_wording(
    tmp_path: Path, method: str | None, workload: bool,
) -> None:
    capsule = _recorded(tmp_path, method, workload=workload)

    assert proxy_only_recorder(capsule) is None
    assert "was killed" in incomplete_capsule_message("no-manifest", capsule)
