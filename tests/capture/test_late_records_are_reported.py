"""A record that arrives after its capsule was finished is not written, and the log says so."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import EventRecorder
from novafabric.capture.hooks import _fail_open


def _late(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [m for m in caplog.messages if "was finished" in m]


@pytest.mark.parametrize(
    ("append", "stream"),
    [
        (lambda w: w.append_model_call({"content": "secret"}), "model-calls.jsonl"),
        (lambda w: w.append_tool_call({"content": "secret"}), "tool-calls.jsonl"),
        (lambda w: w.append_trace_span({"content": "secret"}), "trace.jsonl"),
    ],
    ids=["model", "tool", "span"],
)
def test_a_late_record_is_reported_once_per_stream(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    append: Callable[[CapsuleWriter], None],
    stream: str,
) -> None:
    writer = CapsuleWriter("01RUN", tmp_path)
    writer.open()
    append(writer)
    before = (tmp_path / "01RUN" / stream).read_bytes()
    assert _late(caplog) == []
    writer._seal_appends()

    with caplog.at_level(logging.WARNING):
        append(writer)
        append(writer)

    assert (tmp_path / "01RUN" / stream).read_bytes() == before
    [message] = _late(caplog)
    assert stream in message
    assert "01RUN" in message
    assert "secret" not in message


def test_a_late_event_is_reported_once_per_stream(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = EventRecorder(tmp_path, "01RUN", "01RUN")
    recorder._append("policy-events.jsonl", {"n": 1})
    recorder.close()

    with caplog.at_level(logging.WARNING):
        recorder._append("policy-events.jsonl", {"n": 2})
        recorder._append("policy-events.jsonl", {"n": 3})

    assert (tmp_path / "policy-events.jsonl").read_text() == '{"n":1}\n'
    [message] = _late(caplog)
    assert "policy-events.jsonl" in message


@pytest.mark.parametrize(
    ("active", "said"),
    [(True, "counted in capture-health.json"), (False, "recorded in this log only")],
)
def test_a_lost_record_is_said_to_be_counted_only_where_it_is(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    active: bool,
    said: str,
) -> None:
    """The last spool event of a run is written after the capsule: nothing counts its loss."""
    recorder = EventRecorder(tmp_path, "01RUN", "01RUN") if active else None
    monkeypatch.setattr(_fail_open, "get_current_recorder", lambda: recorder)
    monkeypatch.setattr(_fail_open, "_warned", set())

    with caplog.at_level(logging.WARNING):
        _fail_open.note_capture_failure("spool-sink", "spool", ValueError("secret"))

    [message] = [m for m in caplog.messages if "capture fail-open: the spool-sink" in m]
    assert said in message
    assert "secret" not in message
    if recorder is not None:
        recorder.finalize_health()
        assert (tmp_path / "capture-health.json").exists()
