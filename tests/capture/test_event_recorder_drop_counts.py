"""EventRecorder fail-open observability (v0.61 audit, Wave 1).

The recorder's fail-open contract (never block the workload) stays intact,
but swallowed failures must stop being invisible: each dropped event is
counted per stream, the first drop per stream logs one rate-limited
warning, and `finalize_health()` writes a `capture-health.json` block into
the capsule — only when something was actually dropped, so clean captures
are byte-identical to before.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from novafabric._capsule_incomplete import HEALTH_UNWRITTEN_KEY, health_report_unwritten
from novafabric.capture import event_recorder
from novafabric.capture.event_recorder import EventRecorder


def _recorder(capsule_dir: Path) -> EventRecorder:
    return EventRecorder(capsule_dir=capsule_dir, run_id="r-1", capsule_id="r-1")


def _broken_dir(tmp_path: Path) -> Path:
    """A 'directory' path that is actually a file — every append fails."""
    p = tmp_path / "not-a-dir"
    p.write_text("occupied")
    return p


def test_successful_records_leave_no_drops(tmp_path: Path) -> None:
    rec = _recorder(tmp_path)
    rec.record_file_event(operation="read", path="/x")
    assert rec.drop_counts == {}


def test_failed_append_is_counted_not_raised(tmp_path: Path) -> None:
    rec = _recorder(_broken_dir(tmp_path))
    rec.record_file_event(operation="read", path="/x")  # must not raise
    rec.record_file_event(operation="write", path="/y")
    assert rec.drop_counts == {"file_events.jsonl": 2}


def test_first_drop_per_stream_logs_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rec = _recorder(_broken_dir(tmp_path))
    with caplog.at_level(logging.WARNING, logger="novafabric.capture.event_recorder"):
        rec.record_file_event(operation="read", path="/a")
        rec.record_file_event(operation="read", path="/b")
        rec.record_file_event(operation="read", path="/c")
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "file_events.jsonl" in warnings[0].getMessage()


def test_finalize_health_writes_drop_report(tmp_path: Path) -> None:
    broken = _broken_dir(tmp_path)
    rec = _recorder(broken)
    rec.record_file_event(operation="read", path="/x")
    # Health report goes to a WRITABLE dir (the real capsule dir at run end).
    out_dir = tmp_path / "capsule"
    out_dir.mkdir()
    rec.finalize_health(out_dir)
    report = json.loads((out_dir / "capture-health.json").read_text())
    assert report["run_id"] == "r-1"
    assert report["dropped_events"] == {"file_events.jsonl": 1}


def test_finalize_health_writes_nothing_when_clean(tmp_path: Path) -> None:
    rec = _recorder(tmp_path)
    rec.record_file_event(operation="read", path="/x")
    rec.finalize_health(tmp_path)
    assert not (tmp_path / "capture-health.json").exists()


def test_finalize_health_is_itself_fail_open(tmp_path: Path) -> None:
    rec = _recorder(_broken_dir(tmp_path))
    rec.record_file_event(operation="read", path="/x")
    # Writing the report to an unwritable target must not raise either.
    rec.finalize_health(_broken_dir(tmp_path))


def test_a_health_report_that_cannot_be_written_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Without the report the capsule reads as a clean run."""
    rec = _recorder(_broken_dir(tmp_path))
    rec.record_file_event(operation="read", path="/x")

    def full_disk(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(event_recorder, "replace_capsule_file", full_disk)
    caplog.clear()
    rec.finalize_health(tmp_path)

    (warning,) = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert "could not write capture-health.json" in warning
    assert "OSError" in warning and "file_events.jsonl" in warning


def test_an_unwritten_health_report_hands_back_the_counts_for_the_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _recorder(_broken_dir(tmp_path))
    rec.record_file_event(operation="read", path="/x")

    def full_disk(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(event_recorder, "replace_capsule_file", full_disk)
    note = rec.finalize_health(tmp_path)

    assert note is not None and "OSError" in note
    manifest = {"metadata": {HEALTH_UNWRITTEN_KEY: note}}
    assert health_report_unwritten(manifest) == {"file_events.jsonl": 1}
    assert health_report_unwritten({"metadata": {}}) is None


def test_a_written_or_unneeded_health_report_hands_back_nothing(tmp_path: Path) -> None:
    clean = _recorder(tmp_path)
    assert clean.finalize_health(tmp_path) is None
    lossy = _recorder(_broken_dir(tmp_path))
    lossy.record_file_event(operation="read", path="/x")
    assert lossy.finalize_health(tmp_path) is None
