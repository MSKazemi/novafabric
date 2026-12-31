"""Tests for the capture→spool write integration (ADR-0092 slice C / C0).

The ``SpoolSink`` converts a captured event into a schema-valid EventEnvelope v1
record and writes it to a NovaFabric spool (the Go-backed durable queue the
resident drain forwards to the collector tier). Pure-Python spool fallback is
used here, so these run on the laptop without ``libnovaspool.so``.
"""
from __future__ import annotations

import errno
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jsonschema
import pytest

from novafabric.capture._ulid import new_ulid
from novafabric.capture.spool_sink import SpoolSink, emit_call_events_from_capsule

_HEADER_SIZE = 16  # 16-byte binary spool segment header (matches Go segment.go)
_SCHEMA_PATH = (
    Path(__file__).parent.parent.parent
    / "schemas"
    / "event-envelope-v1"
    / "envelope-v1.json"
)


def _read_envelopes(spool_dir: Path) -> list[dict]:
    """Return every EventEnvelope record committed to the spool, in file order."""
    envelopes: list[dict] = []
    for seg in sorted(spool_dir.glob("*.jsonl")):
        body = seg.read_bytes()[_HEADER_SIZE:]
        for line in body.splitlines():
            if line.strip():
                envelopes.append(json.loads(line))
    return envelopes


def test_emit_event_writes_schema_valid_envelope_to_spool(tmp_path: Path) -> None:
    run_id = new_ulid()
    sink = SpoolSink(tmp_path / "spool")
    sink.emit_event(event_type="model_call", run_id=run_id, agent_id="agent-1")
    sink.close()

    envelopes = _read_envelopes(tmp_path / "spool")
    assert len(envelopes) == 1

    schema = json.loads(_SCHEMA_PATH.read_text())
    jsonschema.validate(envelopes[0], schema)  # raises on violation
    assert envelopes[0]["event_type"] == "model_call"
    assert envelopes[0]["run_id"] == run_id


def test_emit_event_preserves_payload_and_defaults_global_run_id(tmp_path: Path) -> None:
    run_id = new_ulid()
    sink = SpoolSink(tmp_path / "spool")
    sink.emit_event(
        event_type="tool_call",
        run_id=run_id,
        agent_id="agent-1",
        payload={"tool": "search", "args": {"q": "x"}},
    )
    sink.close()

    [env] = _read_envelopes(tmp_path / "spool")
    assert env["payload"] == {"tool": "search", "args": {"q": "x"}}
    # global_run_id defaults to run_id for STANDALONE/PARENT capsules.
    assert env["global_run_id"] == run_id
    assert env["parent_run_id"] is None


def test_multiple_emits_write_one_record_each(tmp_path: Path) -> None:
    run_id = new_ulid()
    sink = SpoolSink(tmp_path / "spool")
    for _ in range(5):
        sink.emit_event(event_type="span", run_id=run_id, agent_id="agent-1")
    sink.close()

    assert len(_read_envelopes(tmp_path / "spool")) == 5


def test_emit_event_is_fail_open_on_write_error(tmp_path: Path) -> None:
    """A spool write failure must never surface to the agent workflow."""
    sink = SpoolSink(tmp_path / "spool")

    def _boom(_: object) -> None:
        raise OSError("spool full")

    sink._spool.write = _boom  # type: ignore[method-assign]
    # Must not raise.
    sink.emit_event(event_type="run.start", run_id=new_ulid(), agent_id="agent-1")
    sink.close()


# ---------------------------------------------------------------------------
# emit_call_events_from_capsule (ADR-0220 follow-up)
# ---------------------------------------------------------------------------


def _write_jsonl(path: Path, *records: dict) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def test_emit_call_events_emits_completed_and_failed_model_calls(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "capsule"
    capsule_dir.mkdir()
    _write_jsonl(
        capsule_dir / "model-calls.jsonl",
        {"gen_ai.request.model": "gpt-4", "status": "success", "duration_ms": 120},
        {"gen_ai.request.model": "claude-3", "status": "error", "duration_ms": 50},
    )
    (capsule_dir / "tool-calls.jsonl").write_text("")
    run_id = new_ulid()
    sink = SpoolSink(tmp_path / "spool")

    emit_call_events_from_capsule(sink, capsule_dir, run_id=run_id, agent_id="agent-1")
    sink.close()

    envelopes = _read_envelopes(tmp_path / "spool")
    schema = json.loads(_SCHEMA_PATH.read_text())
    for env in envelopes:
        jsonschema.validate(env, schema)
    types = [e["event_type"] for e in envelopes]
    assert types == ["ModelCallCompleted", "ModelCallFailed"]
    assert envelopes[0]["payload"]["model_id"] == "gpt-4"
    assert envelopes[1]["payload"]["model_id"] == "claude-3"


def test_emit_call_events_emits_completed_tool_calls(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "capsule"
    capsule_dir.mkdir()
    (capsule_dir / "model-calls.jsonl").write_text("")
    _write_jsonl(
        capsule_dir / "tool-calls.jsonl",
        {"tool_name": "search", "status": "success", "duration_ms": 30, "mutates": False},
    )
    run_id = new_ulid()
    sink = SpoolSink(tmp_path / "spool")

    emit_call_events_from_capsule(sink, capsule_dir, run_id=run_id, agent_id="agent-1")
    sink.close()

    [env] = _read_envelopes(tmp_path / "spool")
    assert env["event_type"] == "ToolCallCompleted"
    assert env["payload"]["tool_name"] == "search"
    assert env["payload"]["mutates"] is False


def test_emit_call_events_sends_unnamed_model_calls_and_skips_unnamed_tools(
    tmp_path: Path,
) -> None:
    """The cost stores count a model call without a model; a tool without a name is skipped."""
    capsule_dir = tmp_path / "capsule"
    capsule_dir.mkdir()
    _write_jsonl(capsule_dir / "model-calls.jsonl", {"status": "success"})
    _write_jsonl(capsule_dir / "tool-calls.jsonl", {"status": "success"})
    sink = SpoolSink(tmp_path / "spool")

    emit_call_events_from_capsule(
        sink, capsule_dir, run_id=new_ulid(), agent_id="agent-1"
    )
    sink.close()

    [env] = _read_envelopes(tmp_path / "spool")
    assert env["event_type"] == "ModelCallCompleted"
    assert env["payload"]["model_id"] is None


def test_emit_call_events_skips_malformed_json_lines(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "capsule"
    capsule_dir.mkdir()
    (capsule_dir / "model-calls.jsonl").write_text(
        "not valid json\n" + json.dumps({"gen_ai.request.model": "gpt-4", "status": "success"}) + "\n"
    )
    (capsule_dir / "tool-calls.jsonl").write_text("")
    sink = SpoolSink(tmp_path / "spool")

    emit_call_events_from_capsule(
        sink, capsule_dir, run_id=new_ulid(), agent_id="agent-1"
    )
    sink.close()

    [env] = _read_envelopes(tmp_path / "spool")
    assert env["payload"]["model_id"] == "gpt-4"


def test_emit_call_events_is_fail_open_on_missing_files(tmp_path: Path) -> None:
    """Neither file existing (e.g. a run with zero model/tool calls) must not raise."""
    capsule_dir = tmp_path / "empty-capsule"
    capsule_dir.mkdir()
    sink = SpoolSink(tmp_path / "spool")

    emit_call_events_from_capsule(
        sink, capsule_dir, run_id=new_ulid(), agent_id="agent-1"
    )  # must not raise
    sink.close()

    assert _read_envelopes(tmp_path / "spool") == []


def test_re_emitted_calls_keep_the_time_of_the_call(tmp_path: Path) -> None:
    """Every re-emitted call was stamped with the time of re-emission."""
    called = "2020-01-02T03:04:05+00:00"
    (tmp_path / "model-calls.jsonl").write_text(
        json.dumps({"gen_ai.request.model": "m", "status": "success", "started_at": called})
        + "\n"
    )
    # Not a time: the envelope falls back to the emission time and stays valid.
    (tmp_path / "tool-calls.jsonl").write_text(
        json.dumps({"tool_name": "t", "status": "success", "started_at": "yesterday"}) + "\n"
    )
    sink = SpoolSink(tmp_path / "spool")
    emit_call_events_from_capsule(sink, tmp_path, run_id=new_ulid(), agent_id="a")
    sink.close()

    model, tool = _read_envelopes(tmp_path / "spool")
    assert model["started_at"] == called
    assert tool["started_at"] != "yesterday"
    schema = json.loads(_SCHEMA_PATH.read_text())
    for envelope in (model, tool):
        jsonschema.validate(envelope, schema)


#: What the Go reader takes (``time.RFC3339Nano``) and the schema's ``date-time``.
_RFC3339 = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)")


@pytest.mark.parametrize(
    ("recorded", "written"),
    [
        ("2026-12-24T05:00:00.123456789Z", "2026-12-24T05:00:00.123456789Z"),
        ("2026-12-24T07:30:00+02:30", "2026-12-24T07:30:00+02:30"),
        ("20261224T073000+0230", "2026-12-24T05:00:00+00:00"),
        ("2026-12-24T05:00+00:00", "2026-12-24T05:00:00+00:00"),
        ("2026-W52-4T05:00:00Z", "2026-12-24T05:00:00+00:00"),
        ("2026-12-24T05:00:00,250Z", "2026-12-24T05:00:00.250000+00:00"),
    ],
)
def test_a_recorded_time_is_written_as_rfc3339(
    tmp_path: Path, recorded: str, written: str
) -> None:
    """The Go reader refuses the whole event for any other ISO 8601 form."""
    _write_jsonl(
        tmp_path / "tool-calls.jsonl",
        {"tool_name": "t", "status": "success", "started_at": recorded},
    )
    sink = SpoolSink(tmp_path / "spool")
    emit_call_events_from_capsule(sink, tmp_path, run_id=new_ulid(), agent_id="a")
    sink.close()

    (envelope,) = _read_envelopes(tmp_path / "spool")
    assert envelope["started_at"] == written
    assert _RFC3339.fullmatch(envelope["started_at"])


def test_the_time_of_emission_has_milliseconds(tmp_path: Path) -> None:
    sink = SpoolSink(tmp_path / "spool")
    before = datetime.now(timezone.utc) - timedelta(milliseconds=1)
    sink.emit_event(event_type="RunStarted", run_id=new_ulid(), agent_id="a")
    after = datetime.now(timezone.utc)
    sink.close()

    (envelope,) = _read_envelopes(tmp_path / "spool")
    assert re.search(r"T\d\d:\d\d:\d\d\.\d{3}\+00:00$", envelope["started_at"])
    assert before <= datetime.fromisoformat(envelope["started_at"]) <= after


def test_an_event_with_nan_is_still_json(tmp_path: Path) -> None:
    """``NaN`` made the event unreadable to Go, which then lost its run_id."""
    sink = SpoolSink(tmp_path / "spool")
    payload = {"duration_ms": float("nan"), "n": [float("inf"), {"x": float("-inf")}, 1.5, 7]}
    sink.emit_event(event_type="RunStarted", run_id=new_ulid(), agent_id="a", payload=payload)
    sink.close()

    (envelope,) = _read_envelopes(tmp_path / "spool")
    assert envelope["payload"] == {"duration_ms": None, "n": [None, {"x": None}, 1.5, 7]}


@pytest.mark.parametrize("failing", ["write_fsync", "commit_link"])
def test_a_full_disk_drops_the_event_without_raising_or_leaving_a_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    from novafabric.collector_cffi import spool as spool_mod

    monkeypatch.setattr(spool_mod, "_find_libnovaspool", lambda: None)
    sink = SpoolSink(tmp_path / "spool")

    def full(*_: object, **__: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(spool_mod.os, "fsync" if failing == "write_fsync" else "link", full)
    sink.emit_event(event_type="tool_call", run_id=new_ulid(), agent_id="agent-1")
    monkeypatch.undo()

    assert sink.dropped == 1
    leftovers = [p.name for p in (tmp_path / "spool").iterdir() if ".jsonl" in p.name]
    assert leftovers == []

