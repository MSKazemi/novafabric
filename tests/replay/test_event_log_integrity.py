"""A replay event log that lost a line is never read as complete.

The replayed process writes what the dispatchers did to the event log, and the engine
scores the replay from it. A write used to fail silently (``OSError`` swallowed, so the
workload is never disturbed): a lost ``model_live`` line read as no live call, and the
replay could be called faithful. Each line now carries its writer and a per-writer
sequence number, and each writer keeps a ledger -- a sibling file opened once and then
overwritten in place -- of the numbers it tried to write. A gap, or a number the ledger
holds that the log lacks, is the divergence ``event_log_incomplete``.

Writes are made to fail by replacing ``open`` in the writer's module, never by file
modes, so the tests hold under root as well.
"""

from __future__ import annotations

import builtins
import errno
import os
from pathlib import Path
from typing import Any

import pytest

from novafabric.replay import _child_observer
from novafabric.replay._child_observer import EventLog
from novafabric.replay._contract import ReplayEventLog, read_events, summarize
from novafabric.replay._event_log_integrity import (
    EVENT_LOG_INCOMPLETE,
    LEDGER_EVENT,
    SEQ_KEY,
    WRITER_KEY,
    missing_events,
    read_ledgers,
)


class _Disk:
    """``open`` for the writers' module: the event log fails while ``full`` is set."""

    def __init__(self) -> None:
        self.full = False

    def __call__(self, file: Any, *args: Any, **kwargs: Any) -> Any:
        if self.full and str(file).endswith(".jsonl"):
            raise OSError(errno.ENOSPC, "No space left on device", str(file))
        return builtins.open(file, *args, **kwargs)


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> _Disk:
    fake = _Disk()
    monkeypatch.setattr(_child_observer, "open", fake, raising=False)
    return fake


def _log(path: Path) -> list[dict[str, Any]]:
    """What the engine reads: the lines, then the writers' ledgers."""
    return read_events(path) + read_ledgers(path)


def _kinds(events: list[dict[str, Any]], policy: str = "fail") -> list[str]:
    report = summarize([], [], events, divergence_policy=policy, substitute_tools=True)
    return [d["kind"] for d in report.divergences]


@pytest.mark.parametrize("writer", [ReplayEventLog, EventLog])
def test_a_log_that_stays_unwritable_after_a_line_is_incomplete(
    tmp_path: Path, disk: _Disk, writer: type
) -> None:
    path = tmp_path / "events.jsonl"
    log = writer(str(path))
    log.emit("installed")
    disk.full = True  # and it stays full: no later line can show the gap
    log.emit("model_live", surface="lost")
    log.emit("model_live", surface="lost too")
    assert [e["event"] for e in read_events(path)] == ["installed"]
    events = _log(path)
    assert missing_events(events) == 2
    assert EVENT_LOG_INCOMPLETE in _kinds(events)
    assert EVENT_LOG_INCOMPLETE in _kinds(events, policy="warn")  # permissive too


@pytest.mark.parametrize("writer", [ReplayEventLog, EventLog])
def test_a_log_unwritable_from_the_first_line_is_incomplete(
    tmp_path: Path, disk: _Disk, writer: type
) -> None:
    path = tmp_path / "events.jsonl"
    disk.full = True
    log = writer(str(path))
    log.emit("installed")
    log.emit("model_live", surface="lost")
    assert read_events(path) == []
    assert missing_events(_log(path)) == 2


@pytest.mark.parametrize("writer", [ReplayEventLog, EventLog])
def test_a_line_lost_between_two_written_ones_is_a_gap(
    tmp_path: Path, disk: _Disk, writer: type
) -> None:
    path = tmp_path / "events.jsonl"
    log = writer(str(path))
    log.emit("model_served")
    disk.full = True
    log.emit("model_live", surface="lost")
    disk.full = False
    log.emit("model_served")
    assert missing_events(read_events(path)) == 1  # seen without the ledger too
    assert missing_events(_log(path)) == 1


def test_a_complete_log_has_no_gap(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    first, second = ReplayEventLog(path), ReplayEventLog(path)  # two writers, one process
    for n in range(3):
        first.emit("model_served", n=n)
        second.emit("tool_mocked", n=n)
    EventLog(str(path)).emit("network_live", host="127.0.0.1")
    lines = read_events(path)
    assert all(SEQ_KEY in e and WRITER_KEY in e for e in lines)
    ledgers = read_ledgers(path)
    assert len(ledgers) == 3 and {e["event"] for e in ledgers} == {LEDGER_EVENT}
    assert missing_events(lines + ledgers) == 0
    assert EVENT_LOG_INCOMPLETE not in _kinds(lines + ledgers)


def test_a_forked_writer_keeps_its_own_ledger(
    tmp_path: Path, disk: _Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child forked mid-run inherits the writer and its counter, not its ledger."""
    path = tmp_path / "events.jsonl"
    log = ReplayEventLog(path)
    log.emit("installed")
    parent = os.getpid()
    monkeypatch.setattr(_child_observer.os, "getpid", lambda: parent + 100_000)
    log.emit("child_line")  # number 2, from the "child"
    assert missing_events(_log(path)) == 0
    disk.full = True
    log.emit("child_lost")
    assert len(read_ledgers(path)) == 2
    assert missing_events(_log(path)) == 1


def test_missing_events_reads_ledgers_and_numbers() -> None:
    line = {"event": "a", "pid": 1, WRITER_KEY: "w"}
    ledger = {"event": LEDGER_EVENT, "pid": 1, WRITER_KEY: "w", "first_seq": 3, "last_seq": 6}
    assert missing_events([{**line, SEQ_KEY: 3}, {**line, SEQ_KEY: 4}, ledger]) == 2
    assert missing_events([ledger]) == 4
    assert missing_events([{**line, SEQ_KEY: n} for n in (3, 4, 5, 6)] + [ledger]) == 0
    # A ledger a step behind its last line (a thread race) is not a loss.
    assert missing_events([{**line, SEQ_KEY: 3}, {**line, SEQ_KEY: 4},
                           {**ledger, "last_seq": 3}]) == 0
    # Lines without a number (the stdlib-only install-failure line) are not judged.
    assert missing_events([{"event": "install_failed", "pid": 1},
                           {"event": "x", "pid": 1, SEQ_KEY: "?"}]) == 0


def test_an_unreadable_ledger_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    (tmp_path / "events.jsonl.1.abc.ledger").write_text("not a ledger\n")
    (tmp_path / "events.jsonl.2.abc.ledger").write_bytes(b"\xff\xfe")
    assert read_ledgers(path) == []
    assert read_ledgers(tmp_path / "absent" / "events.jsonl") == []


def test_a_divergence_entry_does_not_carry_the_log_bookkeeping(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    ReplayEventLog(path).emit("divergence", kind="model_queue_exhausted", message="m")
    report = summarize([], [], _log(path), divergence_policy="fail", substitute_tools=True)
    (entry,) = report.divergences
    assert SEQ_KEY not in entry and WRITER_KEY not in entry


def test_a_writer_with_no_path_writes_nothing(tmp_path: Path) -> None:
    ReplayEventLog(None).emit("installed")
    EventLog(None).emit("installed")
    assert list(tmp_path.iterdir()) == []
