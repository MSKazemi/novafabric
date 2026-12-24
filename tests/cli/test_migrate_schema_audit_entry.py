"""``nova migrate-schema`` leaves one chained audit entry for each capsule it changes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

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
def cap(tmp_path: Path) -> Path:
    capsule = tmp_path / "caps" / "run-1"
    capsule.mkdir(parents=True)
    (capsule / "manifest.json").write_text(json.dumps({"run_id": "run-1"}))
    (capsule / "event_log.jsonl").write_text("{}\n")
    done = tmp_path / "caps" / "run-2"
    done.mkdir()
    (done / "manifest.json").write_text(json.dumps({"schema_version": "1.0.0"}))
    return capsule


def _migrate(cap: Path, *args: str) -> int:
    return runner.invoke(app, ["migrate-schema", "--capsule-dir", str(cap.parent), *args]).exit_code


def test_only_the_changed_capsule_is_recorded(cap: Path, log: Path) -> None:
    replaced = hashlib.sha256((cap / "manifest.json").read_bytes()).hexdigest()
    assert _migrate(cap) == 0
    [entry] = [json.loads(line) for line in log.read_text().splitlines()]
    assert (entry["event_type"], entry["resource_id"]) == ("capsule.rewrite", "run-1")
    details = entry["details"]
    assert (details["command"], details["completed"]) == ("nova migrate-schema", True)
    assert details["replaced_manifest_sha256"] == replaced
    assert "event_log.jsonl→model-calls.jsonl" in details["changes"]
    assert AuditLog(log).verify() == []


def test_a_dry_run_is_not_recorded(cap: Path, log: Path) -> None:
    assert _migrate(cap, "--dry-run") == 0
    assert not log.exists()


def test_a_log_that_cannot_take_the_entry_keeps_the_capsule(cap: Path, log: Path) -> None:
    log.mkdir(parents=True)  # a directory where the log should be
    before = {p.name: p.read_bytes() for p in cap.iterdir()}
    log.parent.chmod(0o555)
    try:
        code = _migrate(cap)
    finally:
        log.parent.chmod(0o755)
    assert code == 1
    assert {p.name: p.read_bytes() for p in cap.iterdir()} == before
