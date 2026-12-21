"""The completeness assertion must declare the drops capture actually counted.

The oracle is independent of the capture plane: the workload writes
its own ledger of attempted actions outside the capsule, and loses chosen
records to a real write failure (``RLIMIT_FSIZE``, the "disk full" case).
Before the fix the assertion read drop counts from a manifest key that no
capture path writes (and the capsule schema forbids), so a capsule that had
lost events asserted ``dropped_counts == {}``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric.capture.event_recorder import EventRecorder
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.evidence.completeness import CompletenessAssertion, compute_completeness

_ACTIONS = 5

_WORKLOAD = """\
import os, resource
from pathlib import Path
from novafabric.capture import record

stream = Path(os.environ["NOVAFABRIC_CAPSULE_DIR"]) / "tool-calls.jsonl"
hard = resource.getrlimit(resource.RLIMIT_FSIZE)[1]

@record.tool
def act(i: int) -> int:
    return i

with open({ledger!r}, "a") as ledger:
    for i in range({actions}):
        ledger.write(f"{{i}}\\n")
        if i in {lost!r}:
            resource.setrlimit(resource.RLIMIT_FSIZE, (stream.stat().st_size, hard))
        try:
            act(i)
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (hard, hard))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="needs RLIMIT_FSIZE")
@pytest.mark.parametrize(
    "lost",
    [(), (0,), (2,), (_ACTIONS - 1,), tuple(range(_ACTIONS))],
    ids=["none", "first", "middle", "final", "all"],
)
def test_assertion_declares_every_lost_record(tmp_path: Path, lost: tuple[int, ...]) -> None:
    ledger = tmp_path / "ledger"
    script = tmp_path / "workload.py"
    script.write_text(_WORKLOAD.format(ledger=str(ledger), actions=_ACTIONS, lost=lost))
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, str(script)]
    )
    assert result.exit_code == 0, "capture must not block the workload"

    assertion = compute_completeness(result.capsule_dir, run_id="r")

    attempted = len(ledger.read_text().splitlines())
    persisted = assertion.event_counts["tool-calls.jsonl"]
    dropped = assertion.dropped_counts.get("tool-calls.jsonl", 0)
    assert attempted == _ACTIONS
    assert (persisted, dropped) == (_ACTIONS - len(lost), len(lost))


def _capsule_with_health(tmp_path: Path, body: str) -> Path:
    (tmp_path / "capsule.yaml").write_text("run_id: r\n")
    (tmp_path / "capture-health.json").write_text(body)
    return tmp_path


def test_recorder_report_is_read(tmp_path: Path) -> None:
    (tmp_path / "capsule.yaml").write_text("run_id: r\n")
    recorder = EventRecorder(capsule_dir=tmp_path, run_id="r", capsule_id="r")
    recorder.note_drop("model-calls.jsonl")
    recorder.note_drop("model-calls.jsonl")
    recorder.finalize_health()

    assert compute_completeness(tmp_path, "r").dropped_counts == {"model-calls.jsonl": 2}


@pytest.mark.parametrize(
    "body",
    [
        "{not json",
        "[]",
        '{"dropped_events": [1]}',
        '{"dropped_events": {"model-calls.jsonl": "1"}}',
        '{"dropped_events": {"model-calls.jsonl": -1}}',
        '{"dropped_events": {"model-calls.jsonl": true}}',
    ],
)
def test_unusable_health_report_is_never_asserted_as_no_drops(
    tmp_path: Path, body: str
) -> None:
    capsule = _capsule_with_health(tmp_path, body)
    with pytest.raises(CapsuleRequiredFileError, match="capture-health.json"):
        compute_completeness(capsule, "r")


def test_report_without_drops_stays_empty(tmp_path: Path) -> None:
    # A tamper-only report has an empty dropped_events map.
    capsule = _capsule_with_health(tmp_path, '{"dropped_events": {}}')
    assert compute_completeness(capsule, "r").dropped_counts == {}


def test_recorder_streams_are_counted_and_timed(tmp_path: Path) -> None:
    (tmp_path / "capsule.yaml").write_text("run_id: r\n")
    recorder = EventRecorder(capsule_dir=tmp_path, run_id="r", capsule_id="r")
    recorder.record_guardrail("g", "passed")

    assertion = compute_completeness(tmp_path, "r")

    line = (tmp_path / "guardrail_events.jsonl").read_text()
    stamp = json.loads(line)["timestamp_utc"]
    assert assertion.event_counts == {"guardrail_events.jsonl": 1}
    assert assertion.time_window is not None
    assert (assertion.time_window.first, assertion.time_window.last) == (stamp, stamp)


def test_started_at_and_finished_at_records_give_a_time_window(tmp_path: Path) -> None:
    # Model and tool-call records carry ``started_at`` / ``finished_at``; the
    # window must cover them, first start to last finish.
    (tmp_path / "capsule.yaml").write_text("run_id: r\n")
    rows = [
        {"started_at": "2026-01-01T10:00:05Z", "finished_at": "2026-01-01T10:00:09Z"},
        {"started_at": "2026-01-01T10:00:01Z", "finished_at": "2026-01-01T10:00:03Z"},
    ]
    (tmp_path / "tool-calls.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows)
    )

    assertion = compute_completeness(tmp_path, "r")

    assert assertion.time_window is not None
    assert assertion.time_window.first == "2026-01-01T10:00:01Z"
    assert assertion.time_window.last == "2026-01-01T10:00:09Z"


def test_a_capsule_with_no_recorded_capture_level_says_unknown(tmp_path: Path) -> None:
    # The manifest carries no capture level or hook list, so the assertion
    # must say so explicitly instead of implying an empty scope.
    (tmp_path / "capsule.yaml").write_text("run_id: r\n")

    assertion = compute_completeness(tmp_path, "r")

    assert assertion.capture_level == "unknown"
    assert assertion.active_hooks == []
    assert "not recorded" in CompletenessAssertion.model_fields["capture_level"].description
