"""``nova policy explain`` tells a missing or unreadable audit log from an absent id.

Before the fix, a mistyped ``--audit-log`` created its parent directories (the
``AuditLog`` constructor runs ``mkdir``) and then reported "Decision ID not
found", the same answer as a real miss; a line that was not an audit entry
ended in a pydantic traceback.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.audit import AuditEventType, AuditLog
from novafabric.cli.main import app

runner = CliRunner()


def _explain(decision_id: str, audit_log: Path) -> Result:
    return runner.invoke(
        app, ["policy", "explain", decision_id, "--audit-log", str(audit_log)]
    )


def test_a_recorded_decision_is_printed(tmp_path: Path) -> None:
    log_path = tmp_path / "audit.jsonl"
    AuditLog(log_path).append(
        AuditEventType.POLICY_DENY,
        actor="alice",
        resource_id="asset-1",
        details={"decision_id": "dec-42"},
    )
    result = _explain("dec-42", log_path)
    assert result.exit_code == 0, result.output
    assert '"decision_id": "dec-42"' in result.stdout


def test_a_missing_log_is_not_reported_as_a_missing_decision(tmp_path: Path) -> None:
    log_path = tmp_path / "typo" / "nested" / "audit.jsonl"
    result = _explain("dec-42", log_path)
    assert result.exit_code == 1
    assert "Audit log not found" in result.stderr
    assert "Decision ID not found" not in result.output
    # Read-only: the mistyped path's directories are not created.
    assert not (tmp_path / "typo").exists()


def test_the_default_log_missing_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_path = tmp_path / "xdg" / "novafabric" / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(log_path))
    result = runner.invoke(app, ["policy", "explain", "dec-42"])
    assert result.exit_code == 1
    assert "Audit log not found" in result.stderr
    assert not (tmp_path / "xdg").exists()


def test_a_directory_is_not_read_as_a_log(tmp_path: Path) -> None:
    result = _explain("dec-42", tmp_path)
    assert result.exit_code == 1
    assert "Audit log is not a file" in result.stderr


def test_a_corrupt_line_is_a_clean_error_not_a_traceback(tmp_path: Path) -> None:
    log_path = tmp_path / "audit.jsonl"
    log_path.write_text('{"not": "an audit entry", "secret": "s3cr3t"}\n', encoding="utf-8")
    result = _explain("dec-42", log_path)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "not a valid audit entry" in result.stderr
    # The offending line is not echoed back.
    assert "s3cr3t" not in result.output


def test_a_non_utf8_log_is_a_clean_error(tmp_path: Path) -> None:
    log_path = tmp_path / "audit.jsonl"
    log_path.write_bytes(b"\xff\xfe\x00garbage\n")
    result = _explain("dec-42", log_path)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "not a valid audit entry" in result.stderr


def test_an_empty_log_still_reports_the_missing_decision(tmp_path: Path) -> None:
    log_path = tmp_path / "audit.jsonl"
    log_path.write_text("", encoding="utf-8")
    result = _explain("dec-42", log_path)
    assert result.exit_code == 1
    assert "Decision ID not found" in result.output
