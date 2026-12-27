"""A legal hold is not changed when the audit log cannot take the record of it.

The log is checked before the ledger changes. A record that is lost afterwards is
reported to the caller, who is not told that nothing happened.
"""

from __future__ import annotations

import errno
import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditLog
from novafabric.cli.hold import app
from novafabric.retention import holds as hs


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    path = tmp_path / "chain" / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(path))
    return path


def _break(log: Path) -> None:
    """Leave a directory where the log was: nothing can be appended to it."""
    log.unlink(missing_ok=True)
    log.mkdir(parents=True)


def _lose_appends(monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_: Any, **__: Any) -> Any:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(AuditLog, "append", full)


def _active(registry: str = "r") -> list[str]:
    return [h.hold_id for h in hs.active_holds(registry)]


def test_no_hold_is_placed_when_the_log_takes_no_entry(log: Path) -> None:
    _break(log)
    with pytest.raises(OSError, match="no hold was placed"):
        hs.place_hold("r", "exam", actor="tester")
    assert _active() == []


def test_no_hold_is_released_when_the_log_takes_no_entry(log: Path) -> None:
    hold_id = hs.place_hold("r", "exam", actor="tester").hold_id
    _break(log)
    with pytest.raises(OSError, match="no hold was released"):
        hs.release_hold(hold_id, actor="tester")
    assert _active() == [hold_id]


def test_a_record_lost_after_placing_is_reported(
    log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lose_appends(monkeypatch)
    said: list[str] = []
    record = hs.place_hold("r", "exam", actor="tester", not_recorded=said.append)
    assert _active() == [record.hold_id]
    [message] = said
    assert record.hold_id in message and "not recorded" in message


def test_a_record_lost_after_releasing_is_reported(
    log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold_id = hs.place_hold("r", "exam", actor="tester").hold_id
    _lose_appends(monkeypatch)
    said: list[str] = []
    assert hs.release_hold(hold_id, actor="tester", not_recorded=said.append) == ["r"]
    assert _active() == []
    [message] = said
    assert hold_id in message and "not recorded" in message


def test_what_was_released_is_recorded_when_a_later_ledger_fails(
    log: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold_id = hs.place_hold("r", "exam", actor="tester").hold_id
    line = json.loads((tmp_path / "home" / "registries" / "r" / hs.HOLDS_FILENAME).read_text())
    other = tmp_path / "data" / "registries"
    (other / "s").mkdir(parents=True)
    (other / "s" / hs.HOLDS_FILENAME).write_text(json.dumps({**line, "registry": "s"}) + "\n")
    release_in = hs._release_in
    done: list[Path] = []

    def second_fails(path: Path, *args: Any) -> bool:
        if done:
            raise OSError(30, "Read-only file system")
        done.append(path)
        return release_in(path, *args)

    monkeypatch.setattr(hs, "_release_in", second_fails)
    roots: Iterable[Path] = [other]
    with pytest.raises(OSError, match="Read-only"):
        hs.release_hold(hold_id, actor="tester", extra_roots=roots)
    released = [e for e in AuditLog(log).query() if e.event_type.value == "hold.release"]
    assert [e.resource_id for e in released] == ["r"]


def _run(*args: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, list(args))
    return result.exit_code, " ".join(result.output.split())


def test_the_commands_change_nothing_when_the_log_takes_no_entry(log: Path) -> None:
    hold_id = hs.place_hold("r", "exam", actor="tester").hold_id
    _break(log)
    code, said = _run("release", hold_id)
    assert code == 1 and "no hold was released" in said, said
    code, said = _run("create", "r", "--reason", "second")
    assert code == 1 and "no hold was placed" in said, said
    assert _active() == [hold_id]


def test_the_commands_say_when_the_record_was_lost(
    log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lose_appends(monkeypatch)
    code, said = _run("create", "r", "--reason", "exam")
    [hold_id] = _active()
    assert code == 1 and "Hold created" in said and "not recorded" in said, said
    code, said = _run("release", hold_id)
    assert code == 1 and "Released hold" in said and "not recorded" in said, said
    assert _active() == []


def _fail_on(monkeypatch: pytest.MonkeyPatch, call: str, target: Path) -> None:
    """Make ``os.<call>`` fail for the file at *target* and for no other file."""
    real = getattr(os, call)

    def failing(fd: int, *args: Any) -> Any:
        try:
            same = os.path.samestat(os.fstat(fd), os.stat(target))
        except OSError:
            same = False
        if same:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(fd, *args)

    monkeypatch.setattr(os, call, failing)


@pytest.mark.parametrize("call", ["write", "fsync"])
def test_an_audit_log_that_fails_late_is_reported_for_both_changes(
    log: Path, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    hs.place_hold("r", "exam", actor="tester")  # the log exists from here on
    _fail_on(monkeypatch, call, log)
    said: list[str] = []
    record = hs.place_hold("s", "exam", actor="tester", not_recorded=said.append)
    assert _active("s") == [record.hold_id]
    assert hs.release_hold(record.hold_id, actor="tester", not_recorded=said.append) == ["s"]
    assert _active("s") == []
    assert [m.split()[0] for m in said] == ["hold.create", "hold.release"]
    assert all("not recorded" in m for m in said)


def _recorded(log: Path, event: str) -> list[str]:
    return [e.details["hold_id"] for e in AuditLog(log).query() if e.event_type.value == event]


def test_a_hold_in_the_ledger_is_recorded_when_the_ledger_fsync_fails(
    log: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = hs.place_hold("r", "exam", actor="tester").hold_id
    _fail_on(monkeypatch, "fsync", tmp_path / "home" / "registries" / "r" / hs.HOLDS_FILENAME)
    with pytest.raises(OSError, match="No space"):
        hs.place_hold("r", "second", actor="tester")
    active = _active()
    assert len(active) == 2 and first in active  # it protects, although the call failed
    assert sorted(_recorded(log, "hold.create")) == sorted(active)


def test_a_hold_in_the_ledger_is_reported_when_fsync_and_the_record_both_fail(
    log: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hs.place_hold("r", "exam", actor="tester")
    _lose_appends(monkeypatch)
    _fail_on(monkeypatch, "fsync", tmp_path / "home" / "registries" / "r" / hs.HOLDS_FILENAME)
    said: list[str] = []
    with pytest.raises(OSError, match="No space"):
        hs.place_hold("r", "second", actor="tester", not_recorded=said.append)
    [message] = said
    assert "hold.create" in message and "not recorded" in message


def _tear(monkeypatch: pytest.MonkeyPatch, ledger: Path, kept: int) -> None:
    """Let the next append to *ledger* store *kept* bytes (from the end if negative), then fail."""
    real = os.write
    calls: list[int] = []

    def torn(fd: int, data: Any) -> int:
        try:
            same = os.path.samestat(os.fstat(fd), os.stat(ledger))
        except OSError:
            same = False
        if not same:
            return real(fd, data)
        if calls:
            raise OSError(errno.ENOSPC, "No space left on device")
        calls.append(1)
        return real(fd, bytes(data)[:kept])

    monkeypatch.setattr(os, "write", torn)


@pytest.mark.parametrize("kept", [20, -1], ids=["part of a line", "all but the line end"])
def test_a_torn_line_that_cannot_be_removed_is_audited(
    log: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: int
) -> None:
    first = hs.place_hold("r", "exam", actor="tester").hold_id
    ledger = tmp_path / "home" / "registries" / "r" / hs.HOLDS_FILENAME
    _tear(monkeypatch, ledger, kept)
    _fail_on(monkeypatch, "ftruncate", ledger)
    with pytest.raises(OSError, match="No space"):
        hs.place_hold("r", "second", actor="tester")

    active = _active()
    assert len(active) == 2 and first in active  # the torn line takes effect
    recorded = _recorded(log, "hold.create")
    assert len(recorded) == 2 and recorded[0] == first
    if kept < 0:  # the whole record is there, so the hold has its own id
        assert sorted(recorded) == sorted(active)
    [entry] = [
        e for e in AuditLog(log).query() if e.details.get("hold_id") == recorded[1]
    ]
    assert entry.details["ledger_line"] == "incomplete"


def test_a_torn_line_that_cannot_be_removed_or_recorded_is_reported(
    log: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hs.place_hold("r", "exam", actor="tester")
    ledger = tmp_path / "home" / "registries" / "r" / hs.HOLDS_FILENAME
    _lose_appends(monkeypatch)
    _tear(monkeypatch, ledger, 20)
    _fail_on(monkeypatch, "ftruncate", ledger)
    said: list[str] = []
    with pytest.raises(OSError, match="No space"):
        hs.place_hold("r", "second", actor="tester", not_recorded=said.append)
    [message] = said
    assert "hold.create" in message and "not recorded" in message


def test_a_torn_line_that_is_removed_is_not_audited(
    log: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = hs.place_hold("r", "exam", actor="tester").hold_id
    _tear(monkeypatch, tmp_path / "home" / "registries" / "r" / hs.HOLDS_FILENAME, 20)
    with pytest.raises(OSError, match="No space"):
        hs.place_hold("r", "second", actor="tester")
    assert _active() == [first]
    assert _recorded(log, "hold.create") == [first]
