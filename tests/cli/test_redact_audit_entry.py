"""``nova redact`` leaves one chained audit entry that says what it replaced."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditLog
from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "log" / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(path))
    return path


@pytest.fixture
def cap(tmp_path: Path, log: Path) -> Path:
    capsule = tmp_path / "caps" / "run-1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: run-1\n")
    (capsule / "redaction-proof.json").write_text(
        json.dumps(
            {
                "proof_id": "earlier",
                "findings": [{"finding_id": "f1", "rule_id": "r"}],
                "unsafe_skips": [{"finding_id": "f1"}],
            }
        )
    )
    (capsule / "trace.jsonl").write_text(json.dumps({"k": "AKIA" + "ABCDEFGHIJKLMNOP"}) + "\n")
    return capsule


def _entries(log: Path) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


def test_a_rescan_is_recorded_with_the_files_it_changed(cap: Path, log: Path) -> None:
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 0, result.output
    [entry] = _entries(log)
    assert (entry["event_type"], entry["resource_id"]) == ("capsule.rewrite", "run-1")
    details = entry["details"]
    assert details["command"] == "nova redact"
    assert details["completed"] is True
    assert details["redacted_files"] == ["trace.jsonl"]
    assert (details["findings"], details["redacted_files_count"]) == (1, 1)
    assert details["replaced_proof_id"] == "earlier"
    assert "AKIA" not in log.read_text()
    assert AuditLog(log).verify() == []


def test_dropping_unsafe_skips_is_recorded(cap: Path, log: Path) -> None:
    result = runner.invoke(app, ["redact", str(cap), "--clear-unsafe-skips"])
    assert result.exit_code == 0, result.output
    [entry] = _entries(log)
    assert entry["details"]["replaced_unsafe_skips"] == 1


def test_a_log_that_cannot_take_the_entry_stops_the_redaction(cap: Path, log: Path) -> None:
    log.mkdir(parents=True)  # a directory where the log should be
    before = {p.name: p.read_bytes() for p in cap.iterdir()}
    log.parent.chmod(0o555)
    try:
        result = runner.invoke(app, ["redact", str(cap)])
    finally:
        log.parent.chmod(0o755)
    assert result.exit_code == 1, result.output
    assert "nothing was changed" in result.output
    assert {p.name: p.read_bytes() for p in cap.iterdir()} == before


def test_a_redaction_that_stops_part_way_is_recorded(
    cap: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli import redact

    def _full(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(redact, "_write_proof", _full)
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code != 0
    [entry] = _entries(log)
    assert entry["details"]["completed"] is False
    assert entry["details"]["redacted_files"] == ["trace.jsonl"]


def test_a_change_whose_entry_is_lost_prints_the_record(
    cap: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _full(self: AuditLog, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(AuditLog, "append", _full)
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 1, result.output
    assert '"event_type": "capsule.rewrite"' in result.output


def test_a_refused_redaction_leaves_no_entry(cap: Path, log: Path) -> None:
    (cap / ".seal").mkdir()
    (cap / ".seal" / "manifest.dsse").write_text("{}")
    assert runner.invoke(app, ["redact", str(cap)]).exit_code == 2
    assert _entries(log) == []
