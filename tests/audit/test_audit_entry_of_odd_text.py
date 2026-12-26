r"""A change that is made has its audit entry, whatever text the entry has to hold.

A lone surrogate (a file name or path that is not UTF-8, an escape in a capsule's own JSON)
cannot be written as UTF-8. The append raised for it after the change was made: ``nova
redact`` and ``nova capsule delete`` ended in a traceback and left no record, and ``nova
doctor --recover`` left the capsules after it with their raw files.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditEventType, AuditLog
from novafabric.audit._rewrite import RewriteUnrecordedError, recorded_rewrite
from novafabric.cli.main import app

runner = CliRunner()
KEY = "AKIA" + "ABCDEFGHIJKLMNOP"

needs_byte_names = pytest.mark.skipif(
    sys.platform != "linux", reason="file names that are not UTF-8"
)


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "log" / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(path))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    return path


def _entries(log: Path) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _capsule(store: Path, name: str = "run-1") -> Path:
    capsule = store / name
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {name}\n")
    (capsule / "trace.jsonl").write_text(json.dumps({"k": KEY}) + "\n")
    return capsule


def _odd_store(tmp_path: Path) -> Path:
    return tmp_path / os.fsdecode(b"caps-\xff")


def test_text_utf8_cannot_hold_is_stored_escaped(log: Path) -> None:
    audit = AuditLog(log)
    audit.append(
        event_type=AuditEventType.CAPSULE_REWRITE,
        actor="a\ud800",
        resource_id="r\udcff",
        details={"k\udcff": ["v\udcff", {"n": "\ud800"}], "plain": "è", "count": 1},
    )
    [entry] = _entries(log)
    assert (entry["actor"], entry["resource_id"]) == ("a\\ud800", "r\\udcff")
    assert entry["details"] == {
        "k\\udcff": ["v\\udcff", {"n": "\\ud800"}], "plain": "è", "count": 1,
    }
    assert audit.verify() == []


def test_a_redaction_is_recorded_whatever_the_capsules_proof_says(
    tmp_path: Path, log: Path
) -> None:
    capsule = _capsule(tmp_path / "caps")
    (capsule / "redaction-proof.json").write_text('{"proof_id": "\\ud800", "findings": []}')
    result = runner.invoke(app, ["redact", str(capsule)])
    assert result.exit_code == 0, result.output
    assert KEY not in (capsule / "trace.jsonl").read_text()
    [entry] = _entries(log)
    assert entry["details"]["replaced_proof_id"] == "\\ud800"
    assert entry["details"]["completed"] is True


@needs_byte_names
def test_a_redaction_names_a_file_and_a_store_that_are_not_utf8(
    tmp_path: Path, log: Path
) -> None:
    capsule = _capsule(_odd_store(tmp_path))
    (capsule / "outputs").mkdir()
    odd = capsule / "outputs" / os.fsdecode(b"\xff.txt")
    odd.write_text(KEY)
    result = runner.invoke(app, ["redact", str(capsule)])
    assert result.exit_code == 0, result.output
    assert KEY not in odd.read_text()
    [entry] = _entries(log)
    assert "outputs/\\udcff.txt" in entry["details"]["redacted_files"]
    assert entry["details"]["capsule_dir"].endswith("caps-\\udcff")


@needs_byte_names
def test_a_delete_in_a_store_that_is_not_utf8_is_recorded(
    tmp_path: Path, log: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = _odd_store(tmp_path)
    capsule = _capsule(store)
    result = runner.invoke(
        app,
        ["capsule", "delete", "run-1", "--registry", "r", "--force", "--capsule-dir", str(store)],
    )
    assert result.exit_code == 0, result.output
    assert not capsule.exists()
    [entry] = [e for e in _entries(log) if e["event_type"] == "capsule.delete"]
    assert entry["details"]["capsule_dir"].endswith("caps-\\udcff")
    # The capsule has no created_at, so the sweep warns and names it. Every message must be
    # writable as UTF-8: a log file needs that, and so does pytest-xdist to report this test.
    assert "unreadable capsule" in caplog.text
    for record in caplog.records:
        record.getMessage().encode("utf-8")


def _refuses(self: AuditLog, **_kwargs: object) -> None:
    raise ValueError("not an OSError")


def test_a_delete_whose_entry_fails_for_any_reason_prints_the_record(
    tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path / "caps")
    monkeypatch.setattr(AuditLog, "append", _refuses)
    result = runner.invoke(
        app,
        ["capsule", "delete", "run-1", "--registry", "r", "--force",
         "--capsule-dir", str(capsule.parent)],
    )
    assert result.exit_code == 1, result.output
    assert not capsule.exists()
    assert '"event_type": "capsule.delete"' in result.output


def test_a_rewrite_whose_entry_fails_for_any_reason_carries_the_record(
    tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(AuditLog, "append", _refuses)
    with (
        pytest.raises(RewriteUnrecordedError) as caught,
        recorded_rewrite(tmp_path / "run\udcff", command="c", actor="a") as details,
    ):
        details["odd"] = {1, 2}  # not JSON either
    message = str(caught.value)
    message.encode("utf-8")  # a terminal takes it
    assert '"event_type": "capsule.rewrite"' in message


def _killed(store: Path, name: str) -> Path:
    capsule = store / name
    capsule.mkdir(parents=True)
    (capsule / "trace.jsonl").write_text(json.dumps({"k": KEY}) + "\n")
    return capsule


@needs_byte_names
def test_recovery_in_a_store_that_is_not_utf8_redacts_every_capsule(
    tmp_path: Path, log: Path
) -> None:
    store = _odd_store(tmp_path)
    killed = [_killed(store, name) for name in ("run-1", os.fsdecode(b"run-2\xff"), "run-3")]
    result = runner.invoke(app, ["doctor", "--recover", "--legacy", "--capsules", str(store)])
    assert "Traceback" not in result.output, result.output
    assert result.output.count("recovered run-") == 3
    assert all(KEY not in (c / "trace.jsonl").read_text() for c in killed)
    assert [e["resource_id"] for e in _entries(log)] == ["run-1", "run-2\\udcff", "run-3"]


def test_a_capsule_that_cannot_be_recovered_does_not_stop_the_others(
    tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture import recover

    store = tmp_path / "caps"
    first, second = _killed(store, "run-1"), _killed(store, "run-2")
    redact = recover._redact_recorded

    def _fails_once(run_id: str, *args: Any) -> recover.Outcome:
        if run_id == "run-1":
            raise ValueError("unexpected")
        return redact(run_id, *args)

    monkeypatch.setattr(recover, "_redact_recorded", _fails_once)
    outcomes = recover.recover_capsules(store, legacy=True)
    assert [(o.run_id, o.status) for o in outcomes] == [
        ("run-1", "failed"), ("run-2", "recovered"),
    ]
    assert "unexpected" in outcomes[0].detail
    assert KEY in (first / "trace.jsonl").read_text()
    assert KEY not in (second / "trace.jsonl").read_text()
