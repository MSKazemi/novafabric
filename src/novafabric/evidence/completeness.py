"""Capsule completeness assertion (ADR-0087(a), gap-008).

A :class:`CompletenessAssertion` declares **what the capsule claims to
contain** so an auditor can mechanically distinguish "no events occurred"
from "events were not captured".

Honest limitation (recorded in ADR-0087): the assertion is a claim by the
capture plane about itself — drop counters and the active-hooks list let
auditors cross-check, but no stronger guarantee is claimed.

``dropped_counts`` comes from ``capture-health.json``, which ``nova capture``
writes only when it counted a drop. An empty map therefore means "no drop was
counted", not "nothing was lost": a workload killed before it handed off its
counts, and an action no hook observed all show ``{}``. An in-process (``@agent`` /
framework adapter) capture writes the report when it is released.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleRequiredFileError,
    read_required_capsule_file,
    read_required_capsule_member,
)
from novafabric._capsule_incomplete import health_report_unwritten, incomplete_capsule_kind
from novafabric._lines import split_lines
from novafabric.capture.events import approval_stated_by
from novafabric.capture.streams import CAPSULE_STREAMS
from novafabric.capture.workload_hooks import WIRE_CAPTURE_HOOKS_KEY
from novafabric.compliance.capture_coverage import TOOL_PERMISSION_EVENTS_FILE
from novafabric.evidence.intoto import (
    CapsuleManifestMissingError,
    dsse_sign,
    make_intoto_statement,
)

COMPLETENESS_PREDICATE_TYPE = "https://novafabric.io/completeness/v0"

#: capsule event streams counted by the assertion
_EVENT_STREAMS = (
    "trace.jsonl",
    "model-calls.jsonl",
    "tool-calls.jsonl",
    "assets.jsonl",
    "lineage.jsonl",
    "network_events.jsonl",
    "file_events.jsonl",
    "tool-permission-events.jsonl",
)
#: ... plus every other stream a capture writer appends to (the recorder's).
_COUNTED_STREAMS = _EVENT_STREAMS + tuple(sorted(CAPSULE_STREAMS - set(_EVENT_STREAMS)))

#: the capture plane's drop report (``EventRecorder.finalize_health``)
_HEALTH_REPORT = "capture-health.json"

#: what :func:`compute_coverage` reads whole besides ``capsule.yaml``; a server holds
#: these to its read limits before it asks for coverage.
COVERAGE_FILES: tuple[str, ...] = (*_COUNTED_STREAMS, _HEALTH_REPORT)

#: record keys probed for an event timestamp. Model and tool-call records use
#: ``started_at`` / ``finished_at``; every key a record carries counts, so the
#: window runs from the first start to the last finish.
_TS_KEYS = (
    "started",
    "started_at",
    "timestamp",
    "timestamp_utc",
    "ts",
    "created_at",
    "finished",
    "finished_at",
)


class TimeWindow(BaseModel):
    """First/last event timestamps across all streams."""

    first: str
    last: str


class CompletenessAssertion(BaseModel):
    """What the capsule claims to contain (ADR-0087(a))."""

    schema_version: str = "0.1.0"
    run_id: str
    event_counts: dict[str, int] = Field(
        default_factory=dict,
        description="Per-stream event counts (one entry per capsule stream)",
    )
    unreadable_counts: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Per stream, the lines that are not a JSON object: records nobody can read, "
            "not in event_counts. Only streams that hold one are listed"
        ),
    )
    stated_counts: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Per stream, the records a sender states and NovaFabric did not observe "
            "(imported approvals), not in event_counts. Only streams that hold one are listed"
        ),
    )
    dropped_counts: dict[str, int] = Field(
        default_factory=dict,
        description="Drop counters propagated from the capture plane",
    )
    capture_level: str = Field(
        default="unknown",
        description=(
            "Effective capture level at capture time, or 'unknown' when the "
            "manifest does not record it (not recorded, not 'none')"
        ),
    )
    time_window: TimeWindow | None = None
    active_hooks: list[str] = Field(
        default_factory=list,
        description="Capture hooks/integrations enabled for the run",
    )
    generated_at: str


class StreamCoverage(BaseModel):
    """One capsule stream. There is deliberately no "complete" state."""

    stream: str
    state: Literal["observed", "missing", "unsupported", "unknown"]
    observed: int = Field(description="Readable records in the stream, stated ones apart")
    stated: int = Field(
        default=0, description="Records a sender states and NovaFabric did not observe"
    )
    missing: int = Field(description="Records shown to be lost; a lower bound")
    expected: int | None = Field(
        default=None, description="The manifest's own count, or None: no denominator"
    )


class ImportSpans(BaseModel):
    """What an OTLP import says about the spans it was sent; None is not recorded."""

    seen: int | None = None
    ingested: int | None = None
    skipped: int | None = None
    #: exact repeats of a span in the same request, not counted again
    repeated: int | None = None


class CoverageReport(BaseModel):
    """What was observed, what is known to be lost, and what cannot be told."""

    run_id: str
    capture_mode: str
    capture_level: str
    capture_incomplete: str | None = None
    import_spans: ImportSpans | None = None
    not_captured: list[str] = Field(
        default_factory=list,
        description=(
            "What this capture could not record, whatever the streams hold: the limits of "
            "an import, or model and tool calls when no hook was active or the capture "
            "may have a gap. Empty means nothing is stated, not that nothing was missed"
        ),
    )
    streams: list[StreamCoverage]


#: what an OpenTelemetry import cannot show, compared with ``nova capture``
_NOT_CAPTURED_BY_OTEL_IMPORT = (
    "calls and errors the agent's telemetry did not export as spans",
    "the agent's process: command line, exit code, stdout and stderr",
    "the agent's machine and environment: env.lock describes the importing machine",
    "files the agent read or wrote",
    "network connections the agent opened",
)

#: ``wire_capture`` values under which no capture hook is known to have watched the
#: workload. ``unknown``: the capture could not tell which hook state it had.
_NO_ACTIVE_HOOKS = frozenset(
    {"unavailable", "not-reported", "none-active", "skipped-concurrent", "unknown"}
)

#: manifest fields that count the records of one stream
_MANIFEST_COUNTS = {
    "model-calls.jsonl": "model_call_count",
    "tool-calls.jsonl": "tool_call_count",
}


def _probe_timestamps(capsule_text: str) -> list[str]:
    stamps: list[str] = []
    lines = split_lines(capsule_text)
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        for key in _TS_KEYS:
            value = record.get(key)
            if isinstance(value, str) and value:
                stamps.append(value)
    return stamps


def _read_manifest(capsule_dir: Path) -> dict[str, Any]:
    return _manifest_mapping(capsule_dir) or {}


def _manifest_mapping(capsule_dir: Path) -> dict[str, Any] | None:
    """``capsule.yaml`` as a mapping; None when it is absent or is not one."""
    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError.
    capsule_text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="evidence completeness"
    )
    if capsule_text is None:
        return None
    try:
        loaded = _bounded_yaml.safe_load(capsule_text)
        return loaded if isinstance(loaded, dict) else None
    except _bounded_yaml.YamlLimitError:
        raise
    except yaml.YAMLError:
        return None


def _manifest_drops(capture: dict[str, Any]) -> dict[str, int]:
    """``capture.dropped_counts`` of the manifest. Like the health report, an
    unusable one raises rather than read as "no drops"."""
    raw = capture.get("dropped_counts") or {}
    counts = (
        {str(stream): _recorded_int(value) for stream, value in raw.items()}
        if isinstance(raw, dict)
        else None
    )
    dropped = {stream: n for stream, n in (counts or {}).items() if n is not None}
    if counts is None or len(dropped) != len(counts):
        reason = "capture.dropped_counts is not {stream: count}"
        raise CapsuleRequiredFileError(
            f"capsule.yaml: {reason}; the drop counts cannot be asserted",
            rel="capsule.yaml",
            reason=reason,
        )
    return dropped


def _health_drops(capsule_dir: Path) -> dict[str, int]:
    """Per-stream drops from ``capture-health.json``; ``{}`` when there is none.

    A report that is present but unusable raises
    :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`: it exists because
    capture had a loss or tampering to declare, so it never reads as "no drops".
    """
    text = read_required_capsule_member(
        capsule_dir / _HEALTH_REPORT, operation="evidence completeness"
    )
    if text is None:
        return {}
    try:
        report = json.loads(text)
    except (ValueError, RecursionError):
        report = None
    drops = report.get("dropped_events") if isinstance(report, dict) else None
    if not isinstance(drops, dict) or not all(
        type(n) is int and n >= 0 for n in drops.values()
    ):
        reason = "not a drop report (dropped_events: {stream: count})"
        raise CapsuleRequiredFileError(
            f"{_HEALTH_REPORT}: {reason}; the drop counts cannot be asserted",
            rel=_HEALTH_REPORT,
            reason=reason,
        )
    return drops


def recorded_wire_capture(manifest: dict[str, Any]) -> tuple[str, Any]:
    """``(field, value)`` of the recorded hook state; the value is None when unrecorded.

    Command capture and the SDK write it under ``metadata``; framework adapters
    write it under ``tags``.
    """
    for field in ("metadata", "tags"):
        block = manifest.get(field)
        if isinstance(block, dict) and "wire_capture" in block:
            return f"{field}.wire_capture", block["wire_capture"]
    return "metadata.wire_capture", None


def recorded_capture_level(manifest: dict[str, Any]) -> Any:
    """The capture level a ``capsule.yaml`` records, or ``None``.

    Importers record it under ``metadata``. Native captures record none today.
    """
    capture, metadata = manifest.get("capture"), manifest.get("metadata")
    return (
        (capture.get("level") if isinstance(capture, dict) else None)
        or manifest.get("capture_level")
        or (metadata.get("capture_level") if isinstance(metadata, dict) else None)
    )


def compute_completeness(capsule_dir: Path, run_id: str) -> CompletenessAssertion:
    """Compute the assertion from the capsule's actual contents."""
    counts: dict[str, int] = {}
    unreadable: dict[str, int] = {}
    stated: dict[str, int] = {}
    stamps: list[str] = []
    for stream in _COUNTED_STREAMS:
        # Absent: not counted. Present but unusable (a link, FIFO, directory):
        # CapsuleRequiredFileError -- a signed completeness assertion never
        # reports 0 events for a stream nobody could read.
        capsule_text = read_required_capsule_member(
            capsule_dir / stream, operation="evidence completeness"
        )
        if capsule_text is not None:
            counts[stream], lost = _count_records(capsule_text)
            if apart := _count_stated(stream, capsule_text):
                stated[stream] = apart
                counts[stream] -= apart
            if lost:
                unreadable[stream] = lost
            stamps.extend(_probe_timestamps(capsule_text))

    manifest = _read_manifest(capsule_dir)
    capture = manifest.get("capture")
    capture = capture if isinstance(capture, dict) else {}
    capture_level = str(recorded_capture_level(manifest) or "unknown")
    hooks_raw = capture.get("hooks") or manifest.get("hooks") or []
    active_hooks = [str(h) for h in hooks_raw] if isinstance(hooks_raw, list) else []
    metadata = manifest.get("metadata")
    recorded_hooks = (
        metadata.get(WIRE_CAPTURE_HOOKS_KEY) if isinstance(metadata, dict) else None
    )
    if not active_hooks and isinstance(recorded_hooks, str):
        active_hooks = [h for h in recorded_hooks.split(", ") if h]
    dropped = _manifest_drops(capture)
    # A report capture could not write left its counts in the manifest.
    for stream, n in {
        **(health_report_unwritten(manifest) or {}), **_health_drops(capsule_dir)
    }.items():
        if n:
            dropped[stream] = max(n, dropped.get(stream, 0))

    window = None
    if stamps:
        ordered = sorted(stamps)
        window = TimeWindow(first=ordered[0], last=ordered[-1])

    return CompletenessAssertion(
        run_id=run_id,
        event_counts=counts,
        unreadable_counts=unreadable,
        stated_counts=stated,
        dropped_counts=dropped,
        capture_level=capture_level,
        time_window=window,
        active_hooks=active_hooks,
        generated_at=datetime.now(timezone.utc).isoformat(),
    )


def _count_records(capsule_text: str) -> tuple[int, int]:
    """``(readable, unreadable)`` non-blank lines of a JSON Lines stream."""
    readable = unreadable = 0
    for line in split_lines(capsule_text):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            record = None
        if isinstance(record, dict):
            readable += 1
        else:
            unreadable += 1
    return readable, unreadable


def _count_stated(stream: str, capsule_text: str) -> int:
    """The readable records of *stream* that a sender states: only approvals can be."""
    if stream != "human_approvals.jsonl":
        return 0
    stated = 0
    for line in split_lines(capsule_text):
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        stated += approval_stated_by(record) is not None
    return stated


def _recorded_int(value: Any) -> int | None:
    """A non-negative count as the manifest wrote it, else None (unknown)."""
    text = str(value)
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 18 else None


def _emitters_and_uncertain(capsule_dir: Path) -> tuple[set[str], dict[str, int]]:
    """Streams whose emitter never started, and per stream the drops that may not have
    been lost (``capture-health.json``)."""
    text = read_required_capsule_member(
        capsule_dir / _HEALTH_REPORT, operation="evidence completeness"
    )
    # _health_drops has already refused a report that does not parse.
    report = json.loads(text) if text is not None else {}
    disabled, uncertain = report.get("disabled_emitters"), report.get("uncertain_events")
    return (
        set(disabled) if isinstance(disabled, dict) else set(),
        {k: n for k, n in uncertain.items() if type(n) is int and n > 0}
        if isinstance(uncertain, dict) else {},
    )


def compute_coverage(capsule_dir: Path, run_id: str) -> CoverageReport:
    """Per-stream coverage of one capsule. Not part of the signed assertion.

    A stream with no records and no sign of loss is ``unknown``: nothing in a
    capsule shows that no event happened. So is one whose only sign of loss is a drop
    of which capture does not know whether the record was written after all.
    """
    assertion = compute_completeness(capsule_dir, run_id)
    manifest = _read_manifest(capsule_dir)
    metadata = manifest.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    disabled, uncertain = _emitters_and_uncertain(capsule_dir)

    streams: list[StreamCoverage] = []
    for stream in _COUNTED_STREAMS:
        text = read_required_capsule_member(
            capsule_dir / stream, operation="evidence completeness"
        )
        observed, unreadable = _count_records(text or "")
        apart = _count_stated(stream, text or "")
        observed -= apart
        field = _MANIFEST_COUNTS.get(stream)
        expected = _recorded_int(manifest.get(field)) if field else None
        # Drops are keyed by file name; the signs may overlap, so take the largest.
        missing = max(
            assertion.dropped_counts.get(stream, 0) - uncertain.get(stream, 0),
            unreadable,
            (expected or 0) - observed,
        )
        state: Literal["observed", "missing", "unsupported", "unknown"] = "unknown"
        if missing or stream in disabled:
            state = "missing"
        elif stream in uncertain:
            state = "unknown"
        elif observed:
            state = "observed"
        elif stream == TOOL_PERMISSION_EVENTS_FILE:
            state = "unsupported"
        streams.append(
            StreamCoverage(
                stream=stream,
                state=state,
                observed=observed,
                stated=apart,
                missing=missing,
                expected=expected,
            )
        )

    capture_mode = str(manifest.get("capture_mode") or "unknown")
    spans = None
    if capture_mode == "otel-import":
        spans = ImportSpans(
            **{
                name: _recorded_int(metadata.get(f"otlp.spans_{name}"))
                for name in ("seen", "ingested", "skipped", "repeated")
            }
        )
    not_captured = list(_NOT_CAPTURED_BY_OTEL_IMPORT) if capture_mode == "otel-import" else []
    if _manifest_mapping(capsule_dir) is None:
        not_captured.append(
            "capsule.yaml is absent or is not a mapping, so the record counts, capture "
            "mode, hook state and losses it would state are unknown"
        )
    field, wire_capture = recorded_wire_capture(manifest)
    gap = None
    if isinstance(wire_capture, str) and wire_capture in _NO_ACTIVE_HOOKS:
        gap = "no capture hook is known to have been active"
    elif wire_capture == "scoped-truncated":
        gap = "the capture may have a gap"
    if health_report_unwritten(manifest) is not None:
        not_captured.append(
            "capture-health.json could not be written, so losses it would have listed "
            "may be missing here (metadata.capture_health_not_written)"
        )
    if gap:
        gap = f"{gap} ({field}: {wire_capture})"
        recorded = any(
            s.observed for s in streams if s.stream in ("model-calls.jsonl", "tool-calls.jsonl")
        )
        not_captured.append(
            f"model and tool calls: calls were recorded, but {gap}, so others may be missing"
            if recorded
            else f"model and tool calls: {gap}, so an empty stream does not mean "
            "that no call was made"
        )
    sync = metadata.get("in_pod_capsule_sync")
    if sync in ("failed", "damaged"):
        not_captured.append(
            "model and tool calls: the pod's capsule did not come back whole "
            f"(metadata.in_pod_capsule_sync: {sync}), so calls may be missing"
        )
    return CoverageReport(
        run_id=run_id,
        capture_mode=capture_mode,
        capture_level=assertion.capture_level,
        capture_incomplete=incomplete_capsule_kind(capsule_dir),
        import_spans=spans,
        not_captured=not_captured,
        streams=streams,
    )


def attest_completeness(
    capsule_dir: Path, assertion: CompletenessAssertion, signer: Any
) -> dict[str, Any]:
    """Wrap the assertion in an in-toto statement and DSSE-sign it.

    Subject is the capsule manifest (``capsule.yaml``) digest, matching the
    existing run-statement subject convention.

    Raises:
        CapsuleManifestMissingError: ``capsule.yaml`` is absent or empty.
    """
    manifest = read_required_capsule_file(
        capsule_dir, "capsule.yaml", operation="evidence completeness"
    )
    if not manifest:
        raise CapsuleManifestMissingError
    digest = hashlib.sha256(manifest).hexdigest()
    statement = make_intoto_statement(
        predicate_type=COMPLETENESS_PREDICATE_TYPE,
        subject_name=f"run-capsule/{assertion.run_id}",
        subject_sha256=digest,
        predicate=assertion.model_dump(),
    )
    envelope: dict[str, Any] = dsse_sign(statement, signer)
    return envelope
