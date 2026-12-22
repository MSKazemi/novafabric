"""``nova replay`` prints the same masked text it writes to ``replay_result.yaml``.

The file masks secret-shaped values in names and error text (``write_replay_result``);
the terminal printed the same fields as they came out of the run.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._result import ReplayResult

runner = CliRunner()

SECRET = "AKIA" + "QZ7XK2M4PZT3W6RN"
SAYS = f"marker {SECRET} marker"


def _result(**fields: Any) -> ReplayResult:
    base: dict[str, Any] = {
        "replay_id": "rp-1",
        "replay_of_run_id": "run-1",
        "mode": "mocked",
        "status": "success",
        "start_time": "2026-01-01T00:00:00Z",
        "end_time": "2026-01-01T00:00:01Z",
        "duration_ms": 1,
        "policy_flags_used": [],
        "env_warnings": [],
        "model_calls_available": 1,
        "tool_calls_available": 1,
        "tool_calls_recorded": 1,
    }
    return ReplayResult(**{**base, **fields})


CASES: dict[str, Callable[[], ReplayResult]] = {
    "env_warning": lambda: _result(env_warnings=[{"message": SAYS}]),
    "divergence": lambda: _result(status="failure", divergence_reason=SAYS),
    "error": lambda: _result(
        status="aborted", error={"type": "aborted", "message": SAYS}
    ),
    "live_tool_name": lambda: _result(
        replay_contract={
            "tool_calls_live_by_tool": [{"surface": "mcp", "tool_name": SAYS, "count": 1}]
        }
    ),
    "fidelity_check_name": lambda: _result(
        fidelity={
            "verdict": "failed",
            "reason": SAYS,
            "checks": [{"name": SAYS, "equal": False}],
        }
    ),
    "output_capsule_removed": lambda: _result(
        intervention={"output_capsule_removed": SAYS, "substitution_delivered_to_workload": True}
    ),
    "substitution_note": lambda: _result(
        intervention={
            "substitution_delivered_to_workload": False,
            "substitution_note": SAYS,
        }
    ),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_terminal_shows_no_secret_shaped_value_from_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    capsule = tmp_path / "run-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.dump({"run_id": "run-1"}))
    monkeypatch.setattr(ReplayEngine, "run", lambda self: CASES[case]())

    result = runner.invoke(
        app,
        ["replay", str(capsule), "--mode", "mocked", "--output-dir", str(tmp_path / "out")],
        env={"COLUMNS": "400"},
    )

    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert "marker" in result.output, f"{case}: the field is not printed at all"
    assert SECRET not in result.output, result.output
