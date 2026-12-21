"""Capsule completeness assertion (ADR-0087(a), gap-008).

A :class:`CompletenessAssertion` declares **what the capsule claims to
contain** so an auditor can mechanically distinguish "no events occurred"
from "events were not captured" (EU AI Act Art. 12 distinction).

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
from typing import Any

import yaml
from pydantic import BaseModel, Field

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleRequiredFileError,
    read_required_capsule_file,
    read_required_capsule_member,
)
from novafabric.capture.streams import CAPSULE_STREAMS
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


def _count_lines(capsule_text: str) -> int:
    return sum(1 for line in capsule_text.splitlines() if line.strip())


def _probe_timestamps(capsule_text: str) -> list[str]:
    stamps: list[str] = []
    lines = capsule_text.splitlines()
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
    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError.
    capsule_text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="evidence completeness"
    )
    if capsule_text is None:
        return {}
    try:
        loaded = _bounded_yaml.safe_load(capsule_text)
        return loaded if isinstance(loaded, dict) else {}
    except _bounded_yaml.YamlLimitError:
        raise
    except yaml.YAMLError:
        return {}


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


def compute_completeness(capsule_dir: Path, run_id: str) -> CompletenessAssertion:
    """Compute the assertion from the capsule's actual contents."""
    counts: dict[str, int] = {}
    stamps: list[str] = []
    for stream in _COUNTED_STREAMS:
        # Absent: not counted. Present but unusable (a link, FIFO, directory):
        # CapsuleRequiredFileError -- a signed completeness assertion never
        # reports 0 events for a stream nobody could read.
        capsule_text = read_required_capsule_member(
            capsule_dir / stream, operation="evidence completeness"
        )
        if capsule_text is not None:
            counts[stream] = _count_lines(capsule_text)
            stamps.extend(_probe_timestamps(capsule_text))

    manifest = _read_manifest(capsule_dir)
    capture = manifest.get("capture", {}) if isinstance(manifest, dict) else {}
    capture_level = str(
        capture.get("level") or manifest.get("capture_level") or "unknown"
    )
    hooks_raw = capture.get("hooks") or manifest.get("hooks") or []
    active_hooks = [str(h) for h in hooks_raw] if isinstance(hooks_raw, list) else []
    dropped_raw = capture.get("dropped_counts") or {}
    dropped = (
        {str(k): int(v) for k, v in dropped_raw.items()}
        if isinstance(dropped_raw, dict)
        else {}
    )
    for stream, n in _health_drops(capsule_dir).items():
        if n:
            dropped[stream] = max(n, dropped.get(stream, 0))

    window = None
    if stamps:
        ordered = sorted(stamps)
        window = TimeWindow(first=ordered[0], last=ordered[-1])

    return CompletenessAssertion(
        run_id=run_id,
        event_counts=counts,
        dropped_counts=dropped,
        capture_level=capture_level,
        time_window=window,
        active_hooks=active_hooks,
        generated_at=datetime.now(timezone.utc).isoformat(),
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
