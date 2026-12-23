"""A stored capsule's schema cannot run without end, and an unfinished check is not a pass.

The slow schema below is bounded on purpose (it finishes by itself after a while) and the
tests shrink the deadline, so a regression fails here instead of hanging.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture import _schema_worker
from novafabric.capture.schema_validation import (
    revalidate_tool_calls,
    validate_capsule_tool_calls,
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
