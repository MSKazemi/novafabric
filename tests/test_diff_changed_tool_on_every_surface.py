"""A tool call whose arguments only, or status only, changed is reported as changed.

The engine, ``nova diff`` (text, JSON and ``--assert-no-regressions``) and
``GET /api/diff`` must agree: the pair is changed although its result is the same.
The dashboard badge has the same two cases in
``ui/dashboard/tests/unit/diff-tool-badge.test.tsx``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app as cli_app
from novafabric.serve.app import create_app

TOKEN = "test-token-1234567890abcdef"
runner = CliRunner()

BASE: dict[str, Any] = {
    "tool_call_id": "t1",
    "tool_name": "charge_card",
    "arguments": {"amount": 1},
    "result": "done",
    "status": "success",
}
ONLY_ONE_THING = [
    pytest.param({"arguments": {"amount": 2}}, "arguments_changed", id="arguments-only"),
    pytest.param({"status": "error"}, "status_changed", id="status-only"),
]


def _capsule(root: Path, run_id: str, call: dict[str, Any]) -> Path:
    cap = root / run_id
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    (cap / "tool-calls.jsonl").write_text(json.dumps(call) + "\n")
    return cap


def _runs(tmp_path: Path, over: dict[str, Any]) -> tuple[Path, Path, Path]:
    runs = tmp_path / "runs"
    return runs, _capsule(runs, "run-a", BASE), _capsule(runs, "run-b", {**BASE, **over})


@pytest.mark.parametrize(("over", "flag"), ONLY_ONE_THING)
def test_nova_diff_reports_the_change(tmp_path: Path, over: dict[str, Any], flag: str) -> None:
    _, a, b = _runs(tmp_path, over)

    text = runner.invoke(cli_app, ["diff", str(a), str(b)])
    assert text.exit_code == 0, text.output
    assert "changed=1" in text.output and "~ charge_card" in text.output

    as_json = runner.invoke(cli_app, ["diff", str(a), str(b), "--output-format", "json"])
    (pair,) = json.loads(as_json.stdout)["sections"]["tool_calls"]["pairs"]
    assert pair["changed"] and pair[flag] and not pair["result_changed"]

    gate = runner.invoke(cli_app, ["diff", str(a), str(b), "--assert-no-regressions"])
    assert gate.exit_code == 1, gate.output


@pytest.mark.parametrize(("over", "flag"), ONLY_ONE_THING)
def test_the_api_reports_the_change(tmp_path: Path, over: dict[str, Any], flag: str) -> None:
    runs, _, _ = _runs(tmp_path, over)
    app_ = create_app(
        token=TOKEN, capsule_dir=runs, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app_) as client:
        body = client.get(
            "/api/diff?run_a=run-a&run_b=run-b",
            headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"},
        ).json()

    (pair,) = body["report"]["tool_call_pairs"]
    assert pair["changed"] and pair[flag] and not pair["result_changed"]
    assert body["has_changes"] is True
    assert body["summary"] == {"changed": 1, "added": 0, "removed": 0}
