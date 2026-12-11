"""``DeltaBuffer.replay_since`` never returns a replay with a hole in it.

The gap check compared the checkpoint with the oldest *stored* event only. Two
holes went through it and the client received a partial replay it could not
tell from a complete one:

* events that aged out of the 60 s window but are still stored behind an older
  event: the oldest stored seq is below the checkpoint, so no gap was seen, and
  the aged events were filtered out of the replay;
* events the 60,000-event bound already evicted while everything left is
  recent: the oldest stored event is inside the window, so no gap was seen.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from novafabric.serve.topology import delta_buffer
from novafabric.serve.topology.delta_buffer import DeltaBuffer


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    # Replace the module's ``time`` name only; patching ``time.monotonic`` itself
    # would move the clock for pytest and every other module too.
    monkeypatch.setattr(delta_buffer, "time", SimpleNamespace(monotonic=fake))
    return fake


def _fill(buf: DeltaBuffer, count: int) -> None:
    for i in range(count):
        buf.enqueue({"type": "add_node", "node_id": f"n{i}"})


def test_events_aged_out_after_the_checkpoint_give_no_partial_replay(clock: _Clock) -> None:
    buf = DeltaBuffer()
    _fill(buf, 50)  # seq 1..50, about to age out
    clock.now += 61.0
    _fill(buf, 50)  # seq 51..100, inside the window

    # Events 6..50 are still stored but outside the window; the oldest stored
    # event (seq 1) is below the checkpoint.
    assert buf.replay_since(5) == []


def test_events_evicted_by_the_size_bound_give_no_partial_replay(clock: _Clock) -> None:
    buf = DeltaBuffer()
    buf._MAX_EVENTS = 10  # type: ignore[assignment]
    _fill(buf, 30)  # seq 21..30 retained, all recent

    assert [se.seq for se in buf._deque] == list(range(21, 31))
    assert buf.replay_since(5) == []


def test_a_complete_replay_is_still_returned(clock: _Clock) -> None:
    buf = DeltaBuffer()
    buf._MAX_EVENTS = 10  # type: ignore[assignment]
    _fill(buf, 30)

    assert [e["seq"] for e in buf.replay_since(20)] == list(range(21, 31))
    assert [e["seq"] for e in buf.replay_since(25)] == list(range(26, 31))


def test_checkpoint_zero_still_returns_everything_retained(clock: _Clock) -> None:
    buf = DeltaBuffer()
    _fill(buf, 5)
    clock.now += 61.0
    _fill(buf, 5)

    assert [e["seq"] for e in buf.replay_since(0)] == list(range(6, 11))


def test_a_checkpoint_at_the_latest_event_replays_nothing(clock: _Clock) -> None:
    buf = DeltaBuffer()
    _fill(buf, 5)

    assert buf.replay_since(5) == []
