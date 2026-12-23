"""``nova diff --assert-no-regressions`` must not pass runs that differ or were not read."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

_TOOL = {"tool_call_id": "t1", "tool_name": "rm", "status": "success"}
_MODEL = {
    "model_call_id": "m1",
    "gen_ai.request.model": "alias",
    "gen_ai.response.model": "snapshot-1",
    "status": "success",
}


def _capsule(
    path: Path,
    manifest: dict[str, Any] | None = None,
    tool: dict[str, Any] | None = None,
    model: dict[str, Any] | None = None,
) -> Path:
    path.mkdir(parents=True)
    base = {"run_id": path.name, "status": "success", "exit_code": 0}
    (path / "capsule.yaml").write_text(yaml.safe_dump({**base, **(manifest or {})}))
    for name, record in (("tool-calls.jsonl", tool), ("model-calls.jsonl", model)):
        if record is not None:
            (path / name).write_text(json.dumps(record) + "\n")
    return path


def _gate(a: Path, b: Path) -> int:
    return CliRunner().invoke(
        app, ["diff", str(a), str(b), "--assert-no-regressions"]
    ).exit_code


def test_a_run_that_failed_is_a_difference(tmp_path: Path) -> None:
    ok = _capsule(tmp_path / "a")
    failed = _capsule(tmp_path / "b", {"status": "failure", "exit_code": 1})

    assert _gate(ok, failed) == 1
    assert _gate(ok, _capsule(tmp_path / "c")) == 0


def test_a_boolean_is_not_a_number(tmp_path: Path) -> None:
    a = _capsule(tmp_path / "a", tool={**_TOOL, "arguments": {"recursive": False, "n": 1}})
    b = _capsule(tmp_path / "b", tool={**_TOOL, "arguments": {"recursive": 0, "n": 1}})
    same = _capsule(tmp_path / "c", tool={**_TOOL, "arguments": {"recursive": False, "n": 1.0}})

    assert _gate(a, b) == 1
    assert _gate(a, same) == 0


def test_another_response_model_is_a_difference(tmp_path: Path) -> None:
    a = _capsule(tmp_path / "a", model=_MODEL)
    b = _capsule(tmp_path / "b", model={**_MODEL, "gen_ai.response.model": "snapshot-2"})
    unrecorded = {k: v for k, v in _MODEL.items() if k != "gen_ai.response.model"}

    assert _gate(a, b) == 1
    assert _gate(a, _capsule(tmp_path / "c", model=unrecorded)) == 0


def test_another_error_message_is_a_difference(tmp_path: Path) -> None:
    def failed(message: str) -> dict[str, Any]:
        return {**_TOOL, "status": "error", "error": {"type": "OSError", "message": message}}

    a = _capsule(tmp_path / "a", tool=failed("disk full"))

    assert _gate(a, _capsule(tmp_path / "b", tool=failed("permission denied"))) == 1
    assert _gate(a, _capsule(tmp_path / "c", tool=failed("disk full"))) == 0


def test_another_finish_reason_is_a_difference(tmp_path: Path) -> None:
    def finished(reason: str) -> dict[str, Any]:
        return {**_MODEL, "gen_ai.response.finish_reasons": [reason]}

    a = _capsule(tmp_path / "a", model=finished("stop"))

    assert _gate(a, _capsule(tmp_path / "b", model=finished("length"))) == 1
    assert _gate(a, _capsule(tmp_path / "c", model=finished("stop"))) == 0


def test_an_unfinished_capture_cannot_pass(tmp_path: Path) -> None:
    a = _capsule(tmp_path / "a")
    stopped = _capsule(
        tmp_path / "b", {"metadata": {"capture_incomplete": "capture had not finished"}}
    )

    assert _gate(a, stopped) == 2
    assert _gate(a, _capsule(tmp_path / "c")) == 0
