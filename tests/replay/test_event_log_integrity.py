"""A replay event log that lost a line is never read as complete.

The replayed process writes what the dispatchers did to the event log, and the engine
scores the replay from it. A write used to fail silently (``OSError`` swallowed, so the
workload is never disturbed): a lost ``model_live`` line read as no live call, and the
replay could be called faithful. Each line now carries its writer and a per-writer sequence
number; a gap, or the marker a writer leaves at exit after a failed write, is the
divergence ``event_log_incomplete``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from novafabric.replay._child_observer import EventLog
from novafabric.replay._contract import ReplayEventLog, read_events, summarize
from novafabric.replay._event_log_integrity import (
    EVENT_LOG_INCOMPLETE,
    SEQ_KEY,
    WRITE_FAILED_EVENT,
    WRITER_KEY,
    missing_events,
)

pytestmark = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores the file mode"
)


def _kinds(events: list[dict], policy: str = "fail") -> list[str]:
    report = summarize([], [], events, divergence_policy=policy, substitute_tools=True)
    return [d["kind"] for d in report.divergences]


def _unwritable(path: Path) -> None:
    path.chmod(0o444)


def _writable(path: Path) -> None:
    path.chmod(0o644)


@pytest.mark.parametrize("writer", [ReplayEventLog, EventLog])
def test_a_line_lost_between_two_written_ones_makes_the_log_incomplete(
    tmp_path: Path, writer: type
) -> None:
    path = tmp_path / "events.jsonl"
    log = writer(str(path))
    log.emit("model_served", queue="openai")
    _unwritable(path)
    log.emit("model_live", surface="lost")  # never reaches the file; the workload is not told
    _writable(path)
    log.emit("model_served", queue="openai")
    events = read_events(path)
    assert [e["event"] for e in events] == ["model_served", "model_served"]
    assert missing_events(events) == 1
    assert EVENT_LOG_INCOMPLETE in _kinds(events)
    assert EVENT_LOG_INCOMPLETE in _kinds(events, policy="warn")  # permissive too


def test_a_last_line_lost_is_reported_by_the_writer_at_exit(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    log = ReplayEventLog(path)
    log.emit("installed")
    _unwritable(path)
    log.emit("model_live", surface="lost")
    _writable(path)
    assert missing_events(read_events(path)) == 0  # no later line shows the gap...
    log.report_write_failures()  # ...so the writer says so (registered with atexit)
    events = read_events(path)
    assert events[-1]["event"] == WRITE_FAILED_EVENT and events[-1]["failed"] == 1
    assert missing_events(events) >= 1
    assert EVENT_LOG_INCOMPLETE in _kinds(events)


def test_a_complete_log_has_no_gap(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    first, second = ReplayEventLog(path), ReplayEventLog(path)  # two writers, one process
    for n in range(3):
        first.emit("model_served", n=n)
        second.emit("tool_mocked", n=n)
    EventLog(str(path)).emit("network_live", host="127.0.0.1")
    events = read_events(path)
    assert {(e["pid"], e[WRITER_KEY]) for e in events} and all(SEQ_KEY in e for e in events)
    assert missing_events(events) == 0
    assert EVENT_LOG_INCOMPLETE not in _kinds(events)
    first.report_write_failures()  # nothing failed: writes nothing
    assert len(read_events(path)) == len(events)


def test_a_forked_writer_starts_its_own_sequence_anywhere() -> None:
    """A child forked mid-run inherits the writer's counter: its first line is not 1."""
    events = [
        {"event": "a", "pid": 1, WRITER_KEY: "w", SEQ_KEY: 1},
        {"event": "b", "pid": 1, WRITER_KEY: "w", SEQ_KEY: 2},
        {"event": "c", "pid": 2, WRITER_KEY: "w", SEQ_KEY: 3},
        {"event": "d", "pid": 2, WRITER_KEY: "w", SEQ_KEY: 4},
        {"event": "e", "pid": 1, WRITER_KEY: "w", SEQ_KEY: 3},
    ]
    assert missing_events(events) == 0
    assert missing_events([*events, {"event": "f", "pid": 2, WRITER_KEY: "w", SEQ_KEY: 6}]) == 1


def test_lines_without_a_sequence_are_not_judged() -> None:
    """The stdlib-only install-failure line of the generated sitecustomize has none."""
    events = [{"event": "install_failed", "pid": 1}, {"event": "x", "pid": 1, SEQ_KEY: "?"}]
    assert missing_events(events) == 0


def test_a_divergence_entry_does_not_carry_the_log_bookkeeping(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    ReplayEventLog(path).emit("divergence", kind="model_queue_exhausted", message="m")
    report = summarize([], [], read_events(path), divergence_policy="fail",
                       substitute_tools=True)
    (entry,) = report.divergences
    assert SEQ_KEY not in entry and WRITER_KEY not in entry
