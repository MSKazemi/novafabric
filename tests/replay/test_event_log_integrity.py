"""A replay event log that lost a line is never read as complete.

The replayed process writes what the dispatchers did to the event log, and the engine
scores the replay from it. A write used to fail silently (``OSError`` swallowed, so the
workload is never disturbed): a lost ``model_live`` line read as no live call, and the
replay could be called faithful. Each line now carries its writer and a per-writer
sequence number, and each writer keeps a ledger -- a sibling file opened once and then
overwritten in place, after each line -- of the numbers it tried to write. A gap, a
number the ledger holds that the log lacks, numbered lines with no ledger, or a ledger
that does not read, is the divergence ``event_log_incomplete``.

Writes are made to fail by replacing ``open`` in the writer's module, never by file
modes, so the tests hold under root as well.
"""

from __future__ import annotations

import builtins
import errno
import os
import threading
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
    UNREADABLE_KEY,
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
    events = read_events(path)
    assert [e for e in events if e["event"] == LEDGER_EVENT] == read_ledgers(path)
    return events


def _lines(path: Path) -> list[dict[str, Any]]:
    return [e for e in read_events(path) if e["event"] != LEDGER_EVENT]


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
    assert [e["event"] for e in _lines(path)] == ["installed"]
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
    assert _lines(path) == []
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
    assert missing_events(_log(path)) == 1


def test_a_complete_log_has_no_gap(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    first, second = ReplayEventLog(path), ReplayEventLog(path)  # two writers, one process
    for n in range(3):
        first.emit("model_served", n=n)
        second.emit("tool_mocked", n=n)
    EventLog(str(path)).emit("network_live", host="127.0.0.1")
    lines = _lines(path)
    assert all(SEQ_KEY in e and WRITER_KEY in e for e in lines)
    ledgers = read_ledgers(path)
    assert len(ledgers) == 3 and {e["event"] for e in ledgers} == {LEDGER_EVENT}
    assert missing_events(_log(path)) == 0
    assert EVENT_LOG_INCOMPLETE not in _kinds(_log(path))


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
    # A ledger a step behind its last line (it is written after the line) is not a loss.
    assert missing_events([{**line, SEQ_KEY: 3}, {**line, SEQ_KEY: 4},
                           {**ledger, "last_seq": 3}]) == 0
    # Numbered lines without a ledger: at least one line is unaccounted for.
    assert missing_events([{**line, SEQ_KEY: 1}, {**line, SEQ_KEY: 2}]) == 1
    assert missing_events([{**line, SEQ_KEY: 1}, {**line, SEQ_KEY: 4}]) == 2
    # A ledger that did not read: the same.
    unread = {"event": LEDGER_EVENT, "pid": 1, WRITER_KEY: "w", UNREADABLE_KEY: True}
    assert missing_events([{**line, SEQ_KEY: 1}, unread]) == 1
    assert missing_events([unread]) == 1


def test_an_old_log_without_numbers_or_ledgers_is_judged_as_before() -> None:
    """Lines without a number (an event log from before the numbering, or the stdlib-only
    install-failure line) are not judged, and need no ledger."""
    events = [
        {"event": "install_failed", "pid": 1},
        {"event": "installed", "pid": 1, "policy": "fail", "surfaces": []},
        {"event": "x", "pid": 1, SEQ_KEY: "?"},
    ]
    assert missing_events(events) == 0
    assert EVENT_LOG_INCOMPLETE not in _kinds(events)


@pytest.mark.parametrize(
    "content",
    [b"", b"123 abc 000", b"\xff\xfe", b"not a ledger\n", b"1 w 5 3\n", b"9" * 300],
    ids=["empty", "torn", "binary", "text", "backwards", "too-long"],
)
def test_a_ledger_that_does_not_read_is_incomplete(tmp_path: Path, content: bytes) -> None:
    """An empty ledger is a writer whose first ledger write failed: never complete."""
    path = tmp_path / "events.jsonl"
    ReplayEventLog(path).emit("installed")
    (ledger,) = tmp_path.glob("events.jsonl.*.ledger")
    ledger.write_bytes(content)
    (entry,) = read_ledgers(path)
    assert entry[UNREADABLE_KEY] is True
    assert entry["pid"] == os.getpid() and entry[WRITER_KEY] == _lines(path)[0][WRITER_KEY]
    assert missing_events(_log(path)) == 1
    assert EVENT_LOG_INCOMPLETE in _kinds(_log(path))


def test_lines_without_a_ledger_are_incomplete(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    log = ReplayEventLog(path)
    log.emit("installed")
    log.emit("model_served")
    for ledger in tmp_path.glob("events.jsonl.*.ledger"):
        ledger.unlink()
    assert missing_events(_log(path)) == 1
    assert EVENT_LOG_INCOMPLETE in _kinds(_log(path))


@pytest.mark.parametrize("writer", [ReplayEventLog, EventLog])
def test_a_ledger_that_cannot_be_created_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer: type
) -> None:
    real = os.open

    def no_space(file: Any, *args: Any, **kwargs: Any) -> int:
        if str(file).endswith(".ledger"):
            raise OSError(errno.ENOSPC, "No space left on device", str(file))
        return real(file, *args, **kwargs)

    monkeypatch.setattr(_child_observer.os, "open", no_space)
    path = tmp_path / "events.jsonl"
    log = writer(str(path))
    log.emit("installed")
    log.emit("model_served")
    monkeypatch.undo()
    assert read_ledgers(path) == [] and len(_lines(path)) == 2
    assert EVENT_LOG_INCOMPLETE in _kinds(_log(path))


def test_ledgers_without_a_log_file_are_read(tmp_path: Path, disk: _Disk) -> None:
    path = tmp_path / "events.jsonl"
    disk.full = True
    ReplayEventLog(path).emit("installed")
    assert not path.exists()
    assert missing_events(read_events(path)) == 1


def test_the_ledger_never_falls_behind_under_threads(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    log = ReplayEventLog(path)

    def emit_many() -> None:
        for _ in range(200):
            log.emit("tick")

    threads = [threading.Thread(target=emit_many) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    (ledger,) = read_ledgers(path)
    assert (ledger["first_seq"], ledger["last_seq"]) == (1, 1600)
    assert missing_events(_log(path)) == 0


@pytest.mark.parametrize("first_line_is_lost", [False, True])
def test_the_ledger_keeps_the_lowest_number_when_a_later_one_is_accounted_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disk: _Disk, first_line_is_lost: bool
) -> None:
    """Two threads: line 2 reaches the ledger before line 1 does."""
    held, release = threading.Event(), threading.Event()
    real = _child_observer.json.dumps

    def hold_the_first(obj: Any, **kwargs: Any) -> str:
        if isinstance(obj, dict) and obj.get("event") == "held":
            held.set()
            assert release.wait(30)
        return real(obj, **kwargs)

    monkeypatch.setattr(_child_observer.json, "dumps", hold_the_first)
    path = tmp_path / "events.jsonl"
    log = ReplayEventLog(path)
    slow = threading.Thread(target=log.emit, args=("held",))
    slow.start()
    assert held.wait(30)  # it has taken number 1 and not yet written
    log.emit("tick")
    disk.full = first_line_is_lost
    release.set()
    slow.join(30)

    (ledger,) = read_ledgers(path)
    assert (ledger["first_seq"], ledger["last_seq"]) == (1, 2)
    assert missing_events(_log(path)) == int(first_line_is_lost)
    assert (EVENT_LOG_INCOMPLETE in _kinds(_log(path))) is first_line_is_lost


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
