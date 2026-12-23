"""A stored capsule's schema cannot run without end, and an unfinished check is not a pass.

The slow schema below is bounded on purpose (it finishes by itself after a while) and the
tests shrink the deadline, so a regression fails here instead of hanging.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture import _schema_worker
from novafabric.capture.schema_validation import (
    revalidate_tool_calls,
    validate_capsule_tool_calls,
    write_back_verdicts,
)
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags

pytestmark = pytest.mark.timeout(120)

RUN_ID = "01KSCHEMATIMEBOUND00000001"


def _slow_schema(depth: int = 22) -> dict[str, Any]:
    """Each level applies the next one twice: much work, with no regex."""
    defs: dict[str, Any] = {
        f"d{i}": {"allOf": [{"$ref": f"#/$defs/d{i + 1}"}] * 2} for i in range(depth)
    }
    defs[f"d{depth}"] = {"type": "integer"}
    return {"$defs": defs, "$ref": "#/$defs/d0"}


def _capsule(base: Path, schema: dict[str, Any]) -> Path:
    capsule = base / RUN_ID
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"schema_version": "0.1.0", "run_id": RUN_ID})
    )
    (capsule / "args.json").write_text(json.dumps(schema))
    (capsule / "tool-calls.jsonl").write_text(json.dumps({
        "tool_call_id": "t1", "tool_name": "search", "arguments": 1,
        "arguments_schema_ref": "args.json",
    }) + "\n")
    return capsule


def _records(capsule: Path) -> list[dict[str, Any]]:
    return [json.loads((capsule / "tool-calls.jsonl").read_text())]


def test_a_check_that_finishes_still_reports_drift(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, {"type": "string"})
    not_checked: list[str] = []

    drift = revalidate_tool_calls(_records(capsule), capsule, not_checked=not_checked)

    assert [d["arguments_valid"] for d in drift] == [False]
    assert not_checked == []


def test_an_unfinished_check_has_no_verdict_and_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_schema_worker, "CHECK_TIMEOUT_SECONDS", 0.5)
    capsule = _capsule(tmp_path, _slow_schema())

    report = validate_capsule_tool_calls(capsule)

    assert report.not_checked == 1
    assert report.arguments_checked == 0
    verdict = report.verdicts[0]
    assert verdict is not None
    assert verdict["arguments_valid"] is None
    assert "did not finish" in verdict["errors"][0]["message"]


def test_the_bound_works_outside_the_main_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_schema_worker, "CHECK_TIMEOUT_SECONDS", 0.5)
    capsule = _capsule(tmp_path, _slow_schema())
    not_checked: list[str] = []
    thread = threading.Thread(
        target=revalidate_tool_calls,
        args=(_records(capsule), capsule),
        kwargs={"not_checked": not_checked},
        daemon=True,
    )

    thread.start()
    thread.join(timeout=60)

    assert not thread.is_alive()
    assert not_checked == ["args.json"]


def test_a_used_up_budget_refuses_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_schema_worker, "PASS_BUDGET_SECONDS", 0.0)
    capsule = _capsule(tmp_path, {"type": "integer"})
    not_checked: list[str] = []

    drift = revalidate_tool_calls(_records(capsule), capsule, not_checked=not_checked)

    assert drift == []
    assert not_checked == ["args.json"]


def test_exact_replay_is_not_eligible_after_an_unfinished_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_schema_worker, "CHECK_TIMEOUT_SECONDS", 0.5)
    capsule = _capsule(tmp_path / "runs", _slow_schema())

    result = ReplayEngine(
        capsule_dir=capsule, flags=ReplayFlags(mode="exact"), base_dir=tmp_path / "out"
    ).run()

    assert result.schema_drift_check == "not_checked"
    assert result.exact_eligible is False
    assert "schema drift was not checked" in str(result.exact_reasons)


_REQUEST: dict[str, Any] = {
    "schema": {"type": "string"}, "payload": 1, "target": "arguments",
    "redact_instance": False, "limit": 5,
}


def test_child_start_up_is_charged_to_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        _schema_worker, "_BOOTSTRAP", "import time; time.sleep(1); " + _schema_worker._BOOTSTRAP
    )

    with _schema_worker.SchemaSandbox() as sandbox:
        assert sandbox.evaluate(dict(_REQUEST))["found"]

        assert sandbox._spent >= 1.0


def test_a_start_up_over_the_budget_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_schema_worker, "PASS_BUDGET_SECONDS", 0.5)
    monkeypatch.setattr(_schema_worker, "_BOOTSTRAP", "import time; time.sleep(20)")

    with _schema_worker.SchemaSandbox() as sandbox:
        started = time.monotonic()
        with pytest.raises(_schema_worker.SchemaCheckNotRun):
            sandbox.evaluate(dict(_REQUEST))

        assert time.monotonic() - started < 10
        with pytest.raises(_schema_worker.SchemaCheckNotRun, match="used up"):
            sandbox.evaluate(dict(_REQUEST))


def test_a_schema_too_deep_to_send_does_not_cost_the_child() -> None:
    deep: dict[str, Any] = {}
    for _ in range(100_000):
        deep = {"not": deep}

    with _schema_worker.SchemaSandbox() as sandbox:
        sandbox.evaluate(dict(_REQUEST))
        child = sandbox._proc
        with pytest.raises(_schema_worker.SchemaCheckNotRun, match="RecursionError"):
            sandbox.evaluate({**_REQUEST, "schema": deep})

        assert sandbox.evaluate(dict(_REQUEST))["found"]
        assert sandbox._proc is child


def test_the_child_answers_a_request_it_cannot_parse() -> None:
    reply = _schema_worker._answer("[" * 100_000)

    assert "RecursionError" in reply["aborted"]


def _with_stored_verdict(capsule: Path, arguments_valid: bool) -> str:
    record = _records(capsule)[0]
    record["schema_validation"] = {
        "arguments_valid": arguments_valid, "result_valid": None,
        "errors": [{"target": "arguments", "path": "$", "message": "stored", "keyword": "type"}],
        "checked_at": "2026-01-01T00:00:00.000000Z",
    }
    line = json.dumps(record) + "\n"
    (capsule / "tool-calls.jsonl").write_text(line)
    return line


def test_write_back_replaces_the_verdict_when_the_recheck_finishes(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, {"type": "integer"})
    _with_stored_verdict(capsule, False)

    assert write_back_verdicts(capsule) == 1

    assert _records(capsule)[0]["schema_validation"]["arguments_valid"] is True


@pytest.mark.parametrize("stored", [False, True])
def test_write_back_keeps_the_verdict_when_the_recheck_does_not_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: bool
) -> None:
    monkeypatch.setattr(_schema_worker, "PASS_BUDGET_SECONDS", 0.0)
    capsule = _capsule(tmp_path, {"type": "string"})
    line = _with_stored_verdict(capsule, stored)

    assert write_back_verdicts(capsule) == 0

    assert (capsule / "tool-calls.jsonl").read_text() == line


def test_write_back_keeps_an_unfinished_target_beside_a_finished_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_schema_worker, "CHECK_TIMEOUT_SECONDS", 0.5)
    capsule = _capsule(tmp_path, {"type": "string"})
    (capsule / "slow.json").write_text(json.dumps(_slow_schema()))
    _with_stored_verdict(capsule, True)
    record = _records(capsule)[0]
    record.update(result=1, result_schema_ref="slow.json")
    record["schema_validation"].update(result_valid=False, errors=[
        {"target": "result", "path": "$", "message": "stored", "keyword": "type"}
    ])
    (capsule / "tool-calls.jsonl").write_text(json.dumps(record) + "\n")

    assert write_back_verdicts(capsule) == 1

    verdict = _records(capsule)[0]["schema_validation"]
    assert (verdict["arguments_valid"], verdict["result_valid"]) == (False, False)
    assert [(e["target"], e["message"] == "stored") for e in verdict["errors"]] == [
        ("arguments", False), ("result", True),
    ]
    assert verdict["checked_at"] == "2026-01-01T00:00:00.000000Z"
