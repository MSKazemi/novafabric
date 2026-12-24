"""One torn line neither makes a log unreadable nor swallows the next record."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditEventType, AuditLog
from novafabric.audit.sinks import RotatingFileSink
from novafabric.cli.main import app
from novafabric.lineage._ol_transport import emit_file
from novafabric.promote.bypass_notify import BypassEvent, FileBypassNotifier
from novafabric.serve import token_store

TORN = b'{"entry_id":"to'


def _torn_log(path: Path) -> AuditLog:
    """A log with a good entry, a torn line, then another good entry."""
    log = AuditLog(path)
    log.append(AuditEventType.POLICY_DENY, "a", "r", {"decision_id": "dec-1"})
    with path.open("ab") as fh:
        fh.write(TORN)
    log.append(AuditEventType.POLICY_DENY, "a", "r", {"decision_id": "dec-2"})
    return log


def test_query_reads_past_a_torn_line_and_verify_still_reports_it(tmp_path: Path) -> None:
    log = _torn_log(tmp_path / "audit.jsonl")
    bad: list[int] = []

    entries = log.query("r", bad_lines=bad)

    assert [e.details["decision_id"] for e in entries] == ["dec-1", "dec-2"]
    assert bad == [2]
    assert any(err.startswith("line 2: invalid JSON") for err in log.verify())


def test_query_of_a_whole_log_reports_no_bad_line(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append(AuditEventType.POLICY_DENY, "a", "r")
    bad: list[int] = []

    assert len(log.query(bad_lines=bad)) == 1
    assert bad == []


@pytest.mark.parametrize(("decision", "code"), [("dec-2", 0), ("dec-9", 1)])
def test_policy_explain_names_the_damage(tmp_path: Path, decision: str, code: int) -> None:
    path = tmp_path / "audit.jsonl"
    _torn_log(path)

    result = CliRunner().invoke(
        app, ["policy", "explain", decision, "--audit-log", str(path)]
    )

    assert result.exit_code == code, result.output
    assert "not a valid audit entry" in result.stderr


def test_bypass_notification_starts_on_its_own_line(tmp_path: Path) -> None:
    path = tmp_path / "bypass.jsonl"
    path.write_bytes(TORN)
    event = BypassEvent(
        event_type="bypass_created", capsule_id="c", bypass_uuid="u",
        valid_until="2030-01-01T00:00:00+00:00",
    )

    FileBypassNotifier(path).notify(event)

    lines = path.read_bytes().split(b"\n")
    assert lines[0] == TORN
    assert b'"capsule_id"' in lines[1]


def test_openlineage_file_events_start_on_their_own_line(tmp_path: Path) -> None:
    path = tmp_path / "ol.jsonl"
    path.write_bytes(TORN)

    emit_file([{"n": 1}, {"n": 2}], path)

    assert path.read_bytes() == TORN + b'\n{"n": 1}\n{"n": 2}\n'


def test_openlineage_file_may_be_a_device() -> None:
    emit_file([{"n": 1}], "/dev/null")


def test_audit_follow_file_ends_a_torn_line_once(tmp_path: Path) -> None:
    path = tmp_path / "audit.cef"
    path.write_bytes(TORN)

    for text in ("one\n", "two\n"):
        sink = RotatingFileSink(path)
        sink.write(text)
        sink.close()

    assert path.read_bytes() == TORN + b"\none\ntwo\n"


def test_token_issued_after_a_torn_line_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    path = token_store.tokens_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(TORN)

    token_store.issue("after-torn-line", "t" + "ok-1", "read")

    assert len(token_store.load()) == 1
    assert path.read_bytes().startswith(TORN + b"\n")
