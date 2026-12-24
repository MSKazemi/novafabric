"""An exported Temporal event history JSON file as a Run Capsule (experimental).

The file is untrusted input: it is read offline, bounded in size, events and
nesting, and refused as a whole when it is malformed or contradicts itself
(repeated event ids, two outcomes for one activity). Nothing is executed and
nothing contacts a Temporal service.

Each scheduled activity becomes one tool-call record. What the capsule can say is
what the history says, so:

- the history holds only the *last* attempt of an activity; earlier attempts are a
  count (``retries``), never separate records;
- an activity with no outcome event is ``error``/``TemporalOutcomeUnknown`` -- its
  side effect may or may not have happened;
- ``transport`` is ``non-mcp``; ``mutates`` stays absent, as for an OTLP import,
  because the history does not say;
- child workflows, markers (local activities), Nexus operations and external
  signals are counted, not imported, and make the run ``partial``;
- headers, memo, search attributes and worker identities are never read.

Payloads and failure text follow the OTLP content rule
(:mod:`novafabric.otel.content_gate`): a keyed digest by default, the value only
at ``NOVA_CAPTURE_LEVEL=forensic``/``air_gapped``. Even then, only ``json/*``
payloads are decoded and stored: an opaque blob would pass the secret scan unread.
The file itself is named by a keyed digest of its bytes.

``capture_mode`` is ``manual`` with ``metadata.capture_level:
imported-temporal-history``. A seal proves the capsule did not change after
import, never that the history was true.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import stat
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric._decode_error import without_document
from novafabric._json_depth import loads_bounded
from novafabric.otel.content_gate import (
    ContentDigester,
    ContentMode,
    bound_name,
    resolve_content_mode,
    resolve_digester,
)

if TYPE_CHECKING:
    from novafabric.capture.finalize import FinalizeResult

#: Temporal limits a history to 50 MB and 51 200 events; the JSON form of the
#: former is somewhat larger.
MAX_HISTORY_BYTES = 64 * 1024 * 1024
MAX_EVENTS = 51_200

CAPTURE_LEVEL: Final[str] = "imported-temporal-history"
_EXTENSION_KEY: Final[str] = "io.novafabric.temporal"

_CLOSE_EVENTS: Final[dict[str, tuple[str, str | None]]] = {
    "WorkflowExecutionCompleted": ("success", None),
    "WorkflowExecutionFailed": ("failure", "workflow_failed"),
    "WorkflowExecutionTimedOut": ("failure", "workflow_timed_out"),
    "WorkflowExecutionTerminated": ("aborted", "workflow_terminated"),
    "WorkflowExecutionCanceled": ("aborted", "workflow_canceled"),
    "WorkflowExecutionContinuedAsNew": ("partial", "continued_as_new"),
}
_ACTIVITY_OUTCOMES: Final[dict[str, str]] = {
    "ActivityTaskCompleted": "success",
    "ActivityTaskFailed": "error",
    "ActivityTaskTimedOut": "timeout",
    "ActivityTaskCanceled": "error",
}
#: Events that can stand for work or effects this import does not map.
_NOT_IMPORTED: Final[re.Pattern[str]] = re.compile(
    r"ChildWorkflow|Nexus|MarkerRecorded|ExternalWorkflowExecution"
)
#: Scheduling and bookkeeping events that carry no activity or effect.
_BOOKKEEPING: Final[re.Pattern[str]] = re.compile(
    r"^(WorkflowTask|Timer|WorkflowExecutionSignaled$|WorkflowExecutionCancelRequested$"
    r"|WorkflowExecutionUpdate|WorkflowExecutionOptionsUpdated$|WorkflowPropertiesModified"
    r"|UpsertWorkflowSearchAttributes$|ActivityTaskStarted$|ActivityTaskCancelRequested$)"
)


class JournalImportError(ValueError):
    """The history is unreadable, over a limit, malformed or contradicts itself."""


@dataclass
class Activity:
    scheduled_event_id: int
    activity_id: str
    name: str
    task_queue: str
    scheduled_at: str
    input: Any = None
    started_at: str | None = None
    finished_at: str | None = None
    attempt: int | None = None
    outcome: str | None = None  # the terminal event type
    result: Any = None
    failure: str | None = None


@dataclass
class TemporalHistory:
    activities: list[Activity] = field(default_factory=list)
    status: str = "partial"
    status_reasons: list[str] = field(default_factory=list)
    events_total: int = 0
    not_imported: dict[str, int] = field(default_factory=dict)
    workflow_type: str | None = None
    workflow_input: Any = None
    workflow_result: Any = None
    run_id: str | None = None
    new_execution_run_id: str | None = None
    started_at: str = ""
    finished_at: str = ""
    #: SHA-256 of the file's bytes; written only under the digest key.
    source_sha256: str | None = None


def _refuse_constant(name: str) -> Any:
    raise JournalImportError(f"not JSON: {name}")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise JournalImportError("a JSON object repeats a key")
    return out


def read_history(path: Path) -> TemporalHistory:
    """Read and parse the history file at *path*. Raises :class:`JournalImportError`."""
    try:
        # Non-blocking and regular files only: a FIFO or a device never ends.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise JournalImportError("not a regular file")
            data = handle.read(MAX_HISTORY_BYTES + 1)
    except OSError as exc:
        raise JournalImportError(f"cannot read the history: {exc.strerror}") from exc
    if len(data) > MAX_HISTORY_BYTES:
        raise JournalImportError(f"the history is larger than {MAX_HISTORY_BYTES} bytes")
    try:
        document = json.loads(
            data.decode("utf-8-sig"),
            object_pairs_hook=_unique_keys,
            parse_constant=_refuse_constant,
        )
        # An unpaired surrogate parses but cannot be written back or digested.
        loads_bounded(json.dumps(document, ensure_ascii=False).encode("utf-8").decode())
    except JournalImportError:
        raise
    except (ValueError, RecursionError) as exc:
        raise JournalImportError(
            f"not a readable JSON document: {type(exc).__name__}"
        ) from without_document(exc)
    history = parse_history(document)
    history.source_sha256 = hashlib.sha256(data).hexdigest()
    return history


def _event_type(raw: Any) -> str:
    """``EVENT_TYPE_ACTIVITY_TASK_FAILED`` (CLI) and ``ActivityTaskFailed`` (web UI)."""
    if not isinstance(raw, str) or not 0 < len(raw) <= 128:
        raise JournalImportError("an event has no eventType")
    if raw.startswith("EVENT_TYPE_"):
        return "".join(word.capitalize() for word in raw[len("EVENT_TYPE_") :].split("_"))
    return raw


def _integer(value: Any, what: str) -> int:
    """A positive int64, which proto JSON writes as a string."""
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19:
        value = int(value)
    if not isinstance(value, int) or isinstance(value, bool) or not 0 < value < 2**63:
        raise JournalImportError(f"{what} is not a positive integer")
    return value


def _time(value: Any) -> str:
    if isinstance(value, str) and len(value) <= 64:
        # Temporal writes nanoseconds; datetime keeps microseconds.
        text = re.sub(r"(\.\d{6})\d+", r"\1", value).replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        except (ValueError, OverflowError):
            pass
    raise JournalImportError("an event has no readable eventTime")


def _name(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("name")
    return bound_name(value) if isinstance(value, str) and value else "unknown"


def _message(attrs: dict[str, Any]) -> str | None:
    failure = attrs.get("failure")
    message = failure.get("message") if isinstance(failure, dict) else None
    return message if isinstance(message, str) and message else None


def parse_history(document: Any) -> TemporalHistory:
    """Map a parsed history export (``{"events": [...]}``) to activities and a status."""
    if isinstance(document, dict) and isinstance(document.get("history"), dict):
        document = document["history"]
    events = document.get("events") if isinstance(document, dict) else None
    if not isinstance(events, list) or not events:
        raise JournalImportError("not a Temporal event history: no events")
    if len(events) > MAX_EVENTS:
        raise JournalImportError(f"the history has more than {MAX_EVENTS} events")

    history = TemporalHistory(events_total=len(events))
    by_id: dict[int, Activity] = {}
    not_imported: Counter[str] = Counter()
    reasons: set[str] = set()
    closed: str | None = None
    previous = 0
    for event in events:
        if not isinstance(event, dict):
            raise JournalImportError("an event is not an object")
        event_id = _integer(event.get("eventId"), "eventId")
        if event_id <= previous:
            raise JournalImportError(f"event id {event_id} is repeated or out of order")
        if previous and event_id != previous + 1:
            reasons.add("event_id_gap")
        elif not previous and event_id != 1:
            reasons.add("history_starts_late")
        previous = event_id
        kind = _event_type(event.get("eventType"))
        at = _time(event.get("eventTime"))
        history.started_at = history.started_at or at
        history.finished_at = at
        attrs = event.get(f"{kind[0].lower()}{kind[1:]}EventAttributes")
        attrs = attrs if isinstance(attrs, dict) else {}

        if kind == "WorkflowExecutionStarted":
            history.workflow_type = _name(attrs.get("workflowType"))
            history.workflow_input = attrs.get("input")
            run_id = attrs.get("originalExecutionRunId")
            history.run_id = _name(run_id) if run_id else None
        elif kind == "ActivityTaskScheduled":
            by_id[event_id] = Activity(
                scheduled_event_id=event_id,
                activity_id=_name(attrs.get("activityId")),
                name=_name(attrs.get("activityType")),
                task_queue=_name(attrs.get("taskQueue")),
                scheduled_at=at,
                input=attrs.get("input"),
            )
        elif kind == "ActivityTaskStarted" or kind in _ACTIVITY_OUTCOMES:
            scheduled = _integer(attrs.get("scheduledEventId"), "scheduledEventId")
            activity = by_id.get(scheduled)
            if activity is None:
                reasons.add("orphan_activity_event")
            elif activity.outcome is not None:
                raise JournalImportError(f"activity event {scheduled} has a second outcome")
            elif kind == "ActivityTaskStarted":
                activity.started_at = at
                if "attempt" in attrs:
                    activity.attempt = _integer(attrs["attempt"], "attempt")
            else:
                activity.outcome = kind
                activity.finished_at = at
                activity.result = attrs.get("result")
                activity.failure = _message(attrs)
        elif kind in _CLOSE_EVENTS:
            if closed is not None:
                raise JournalImportError("the history closes the workflow twice")
            closed = kind
            history.workflow_result = attrs.get("result")
            new_run = attrs.get("newExecutionRunId")
            history.new_execution_run_id = _name(new_run) if new_run else None
        elif _NOT_IMPORTED.search(kind):
            not_imported[kind] += 1
            reasons.add("operations_not_imported")
        elif not _BOOKKEEPING.search(kind):
            reasons.add("unknown_event_type")

    history.activities = list(by_id.values())
    history.not_imported = dict(sorted(not_imported.items()))
    status, reason = _CLOSE_EVENTS[closed] if closed else ("partial", "workflow_not_closed")
    outcomes = [a.outcome for a in history.activities]
    ordered = [
        "activity_not_successful"
        if any(o not in (None, "ActivityTaskCompleted") for o in outcomes)
        else None,
        reason,
        "activity_outcome_unknown" if None in outcomes else None,
    ]
    history.status_reasons = [r for r in ordered if r] + sorted(reasons)
    history.status = "partial" if status == "success" and history.status_reasons else status
    return history


# ── capsule writing ──────────────────────────────────────────────────────────


def _payloads(value: Any) -> list[Any]:
    items = value.get("payloads") if isinstance(value, dict) else None
    return items if isinstance(items, list) else []


def _b64(value: Any) -> bytes | None:
    if not isinstance(value, str):
        return None
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return None


def _decode_payload(payload: Any) -> tuple[bool, Any]:
    """``(True, value)`` for a JSON or null payload, else ``(False, None)``."""
    if not isinstance(payload, dict) or not isinstance(payload.get("metadata"), dict):
        return False, None
    encoding = _b64(payload["metadata"].get("encoding"))
    if encoding == b"binary/null":
        return True, None
    data = _b64(payload.get("data"))
    if encoding not in (b"json/plain", b"json/protobuf") or data is None:
        return False, None
    try:
        value = loads_bounded(data.decode("utf-8"), envelope_levels=0)
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        return False, None
    return True, value


def _payload_shape(value: Any, digester: ContentDigester, name: str) -> dict[str, Any]:
    items = _payloads(value)
    chars = sum(
        len(p["data"]) for p in items if isinstance(p, dict) and isinstance(p.get("data"), str)
    )
    return {
        "type": "array",
        "count": len(items),
        "chars": chars,
        "digest": digester.block(name, value),
    }


def _tool_records(
    history: TemporalHistory, mode: ContentMode, digester: ContentDigester
) -> Iterator[dict[str, Any]]:
    for activity in history.activities:
        started = activity.started_at or activity.scheduled_at
        finished = activity.finished_at or started
        elapsed = datetime.fromisoformat(finished.replace("Z", "+00:00")) - (
            datetime.fromisoformat(started.replace("Z", "+00:00"))
        )
        status = _ACTIVITY_OUTCOMES.get(activity.outcome or "", "error")
        record: dict[str, Any] = {
            "schema_version": CAPSULE_SCHEMA_VERSION,
            "started_at": started,
            "finished_at": finished,
            "duration_ms": max(0, int(elapsed.total_seconds() * 1000)),
            "tool_name": activity.name,
            "tool_version": "unknown",
            "tool_provider": "temporal",
            "transport": "non-mcp",
            "mutation_class": "unknown",
            "agent_call_id": None,
            "arguments_schema_ref": None,
            "result_schema_ref": None,
            "status": status,
        }
        if activity.attempt is not None:
            record["retries"] = activity.attempt - 1

        withheld: dict[str, Any] = {}
        for key, value in (("arguments", activity.input), ("result", activity.result)):
            if value is None:
                continue
            decoded = [_decode_payload(p) for p in _payloads(value)]
            if mode is ContentMode.FULL and all(ok for ok, _ in decoded):
                record[key] = {"payloads": [v for _, v in decoded]}
            else:
                withheld[key] = _payload_shape(value, digester, f"temporal.{key}")

        if status != "success":
            kind = activity.outcome or "TemporalOutcomeUnknown"
            message = "no outcome event in the history"
            if activity.outcome:
                message = "activity did not succeed (message withheld)"
            if activity.failure and mode is ContentMode.FULL:
                message = activity.failure
            elif activity.failure:
                withheld["error.message"] = {
                    "type": "string",
                    "chars": len(activity.failure),
                    "digest": digester.block("temporal.error.message", activity.failure),
                }
            record["error"] = {"type": kind, "message": message, "traceback_ref": None}

        facts: dict[str, Any] = {
            "scheduled_event_id": activity.scheduled_event_id,
            "activity_id": activity.activity_id,
            "task_queue": activity.task_queue,
        }
        if withheld:
            facts["content_withheld"] = withheld
        record["extensions"] = {_EXTENSION_KEY: facts}
        yield record


def write_temporal_capsule(
    history: TemporalHistory, base_dir: Path
) -> tuple[Path, FinalizeResult]:
    """Write *history* as a capsule under *base_dir* and finalize it.

    Finalization is the in-process path ``nova capture`` shares: secret scan,
    redaction, digests, gate and, with a signing profile, the seal. It never
    raises; a failure leaves the capsule unsealed and says why.
    """
    from importlib.metadata import version as _pkg_version

    import yaml

    from novafabric.capture._ulid import new_span_id, new_ulid
    from novafabric.capture.capsule import CapsuleWriter
    from novafabric.capture.env import capture_environment, host_info
    from novafabric.capture.finalize import finalize_in_process_capsule
    from novafabric.capture.orchestrator import _now
    from novafabric.capture.replay import minimal_replay_policy

    mode = resolve_content_mode()
    digester = resolve_digester()
    records = list(_tool_records(history, mode, digester))

    run_id = new_ulid()
    now = _now()
    created_at, finished_at = history.started_at, history.finished_at
    span = datetime.fromisoformat(finished_at.replace("Z", "+00:00")) - (
        datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    )
    duration_ms = max(0, int(span.total_seconds() * 1000))

    writer = CapsuleWriter(run_id, base_dir)
    writer.open()
    root_span_id = new_span_id()
    for record in records:
        writer.append_tool_call(
            {"tool_call_id": new_ulid(), "parent_span_id": root_span_id, **record}
        )
    writer.append_trace_span({
        "span_id": root_span_id,
        "parent_span_id": None,
        "name": "novafabric.temporal_import",
        "started_at": created_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "status": "error" if history.status_reasons else "ok",
        "attributes": {"capture_level": CAPTURE_LEVEL},
    })
    env_lock = capture_environment(now, run_id)
    env_lock["runtime"]["wallclock_at_start"] = created_at
    writer.write_text("env.lock", yaml.dump(env_lock, allow_unicode=True))
    writer.write_text("replay.yaml", yaml.dump(minimal_replay_policy(), allow_unicode=True))

    metadata = {
        "capture_level": CAPTURE_LEVEL,
        "temporal.imported_at": now,
        "temporal.events": str(history.events_total),
        "temporal.content": mode.value,
    }
    if digester.key_id is not None:
        metadata["temporal.content_key_id"] = digester.key_id
    for key, value in (
        ("temporal.workflow_type", history.workflow_type),
        ("temporal.run_id", history.run_id),
        ("temporal.new_execution_run_id", history.new_execution_run_id),
        ("temporal.status_reasons", ",".join(history.status_reasons)),
        (
            "temporal.operations_not_imported",
            ",".join(f"{k}:{n}" for k, n in history.not_imported.items()),
        ),
    ):
        if value:
            metadata[key] = value
    for key, payload in (
        # Keyed too: a plain hash would confirm a guess of the withheld content.
        ("temporal.input_file_digest", history.source_sha256),
        ("temporal.workflow_input_digest", history.workflow_input),
        ("temporal.workflow_result_digest", history.workflow_result),
    ):
        if payload is not None:
            digest = digester.block(key, payload)["digest"]
            if digest:
                metadata[key] = digest

    manifest: dict[str, Any] = {
        "schema_version": CAPSULE_SCHEMA_VERSION,
        "run_id": run_id,
        "created_at": created_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "status": history.status,
        "command": [],
        "capture_mode": "manual",
        "novafabric_version": _pkg_version("novafabric"),
        # The workflow ran elsewhere: not this process's directory or Slurm job.
        "working_directory": "(temporal-import)",
        "host": host_info(scheduler_context=False),
        "environment_ref": "env.lock",
        "replay_policy_ref": "replay.yaml",
        "redaction_proof_ref": "redaction-proof.json",
        "trace_ref": "trace.jsonl",
        "trace_root_span_id": root_span_id,
        "model_calls_ref": "model-calls.jsonl",
        "tool_calls_ref": "tool-calls.jsonl",
        "assets_ref": "assets.jsonl",
        "inputs": [],
        "outputs": [],
        "model_call_count": 0,
        "tool_call_count": len(records),
        "mutating_tool_count": 0,
        "metadata": metadata,
    }
    finalized = finalize_in_process_capsule(
        writer.capsule_dir, manifest, run_id=run_id, writer=writer
    )
    return writer.capsule_dir, finalized
