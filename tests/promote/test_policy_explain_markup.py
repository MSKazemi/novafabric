"""``nova policy explain`` prints a decision id literally, never as Rich markup.

Before the fix the "Decision ID not found" message interpolated the caller's id
straight into a Rich markup string: an id such as ``abc[/x]`` ended in a
MarkupError traceback, and ``[bold]abc[/bold]`` lost its brackets.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.audit import AuditEventType, AuditLog
from novafabric.cli.main import app

runner = CliRunner()


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _explain(decision_id: str, audit_log: Path) -> Result:
    return runner.invoke(
        app, ["policy", "explain", decision_id, "--audit-log", str(audit_log)]
    )


@pytest.mark.parametrize("decision_id", ["abc[/x]", "[bold]abc[/bold]", "[/]"])
def test_a_missing_markup_id_is_printed_literally(tmp_path: Path, decision_id: str) -> None:
    log_path = tmp_path / "audit.jsonl"
    log_path.write_text("", encoding="utf-8")

    result = _explain(decision_id, log_path)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert _squash(f"Decision ID not found: {decision_id}") in _squash(result.output)


def test_a_recorded_markup_id_is_still_found(tmp_path: Path) -> None:
    log_path = tmp_path / "audit.jsonl"
    AuditLog(log_path).append(
        AuditEventType.POLICY_DENY,
        actor="alice",
        resource_id="asset-1",
        details={"decision_id": "dec[/x]-7"},
    )

    result = _explain("dec[/x]-7", log_path)

    assert result.exit_code == 0, result.output
    assert '"decision_id": "dec[/x]-7"' in result.stdout


def test_a_plain_missing_id_is_unchanged(tmp_path: Path) -> None:
    log_path = tmp_path / "audit.jsonl"
    log_path.write_text("", encoding="utf-8")

    result = _explain("dec-42", log_path)

    assert result.exit_code == 1
    assert "Decision ID not found: dec-42" in result.output
    assert "\\" not in result.output
