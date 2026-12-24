"""Tool and lineage signals of a promotion dossier, read from the capsule (experimental).

They read what capture or the caller's own code already recorded: the schema verdict of
each tool call, the tool permission decisions, and the declared inputs with their edges in
the lineage store. Nothing is validated again, repaired or written.

Counts keep four outcomes apart. ``unevaluable`` (a record that decides nothing) and
``missing`` (no record) are never added to ``passed`` or ``failed``, and no rate is given.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import read_capsule_text
from novafabric._lines import split_lines
from novafabric.compliance.capture_coverage import (
    TOOL_PERMISSION_EVENTS_FILE,
    TOOL_PERMISSION_EVENTS_LEGACY_FILE,
)
from novafabric.compliance.export._seal_guard import seal_verdict
from novafabric.compliance.tool_permission import ToolPermissionEvent
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import node_id_for, node_ref_for_asset, node_ref_from_edge_dict

_TOOL_CALLS = "tool-calls.jsonl"
_ASSETS = "assets.jsonl"
_MAX_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class SignalCounts:
    passed: int = 0
    failed: int = 0
    #: A record exists and decides nothing, or cannot be relied on.
    unevaluable: int = 0
    #: There is no record where one was expected.
    missing: int = 0


@dataclass(frozen=True)
class RecordEvidence:
    #: ``recorded``, ``incomplete``, ``unverified`` (no verified seal covers the records),
    #: ``none``, ``unreadable`` or ``not_checked``. ``recorded`` does not mean favourable.
    status: str
    counts: SignalCounts | None = None
    message: str = ""


@dataclass(frozen=True)
class LineageEvidence:
    #: As for :class:`RecordEvidence`.
    status: str
    #: Agreement of the lineage store with the capsule, not a judgement of the inputs.
    counts: SignalCounts | None = None
    #: Each declared input: its asset reference and its status when the run used it.
    inputs: tuple[dict[str, str | None], ...] = ()
    message: str = ""


def _records(capsule: Path, name: str) -> tuple[list[dict[str, Any]], int] | None:
    """The JSON objects of *name* and the number of other lines; ``None``: no file.

    Raises for a file that is there and cannot be read as capsule content.
    """
    try:
        text = read_capsule_text(
            capsule, name, operation="promotion dossier", max_bytes=_MAX_BYTES
        )
    except FileNotFoundError:
        return None
    records: list[dict[str, Any]] = []
    unusable = 0
    for line in split_lines(text):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            record = None
        if isinstance(record, dict):
            records.append(record)
        else:
            unusable += 1
    return records, unusable


def _status(
    capsule: Path, names: tuple[str, ...], verified: bool, counts: SignalCounts
) -> str:
    if not verified or seal_verdict(capsule, names).coverage != "bound":
        return "unverified"
    return "incomplete" if counts.unevaluable or counts.missing else "recorded"


def _note(signal: str, status: str, counts: SignalCounts, gaps: list[str]) -> None:
    if status == "unverified":
        gaps.append(f"{signal}: no verified seal covers these records")
    for name in ("failed", "unevaluable", "missing"):
        number = getattr(counts, name)
        if number:
            gaps.append(f"{signal}: {number} {name}")


def _unreadable(signal: str, exc: Exception, gaps: list[str]) -> str:
    message = f"the records could not be read ({type(exc).__name__})"
    gaps.append(f"{signal}: {message}")
    return message


def tool_schema_signal(candidate: Path, verified: bool, gaps: list[str]) -> RecordEvidence:
    """The recorded schema verdicts, two per tool call: its arguments and its result."""
    signal = "tool schemas"
    try:
        found = _records(candidate, _TOOL_CALLS)
        if found is None or found == ([], 0):
            return RecordEvidence("none", message="no tool call is recorded")
        calls, unusable = found
        tally: Counter[str] = Counter(unevaluable=2 * unusable)
        for call in calls:
            verdict = call.get("schema_validation")
            verdict = verdict if isinstance(verdict, dict) else {}
            for target in ("arguments", "result"):
                valid = verdict.get(f"{target}_valid")
                if valid is True:
                    tally["passed"] += 1
                elif valid is False:
                    tally["failed"] += 1
                elif call.get(f"{target}_schema_ref"):
                    tally["unevaluable"] += 1
                else:
                    tally["missing"] += 1
        counts = SignalCounts(**tally)
        status = _status(candidate, (_TOOL_CALLS,), verified, counts)
    except Exception as exc:  # noqa: BLE001 - unreadable is a gap, never a pass
        return RecordEvidence("unreadable", message=_unreadable(signal, exc, gaps))
    _note(signal, status, counts, gaps)
    return RecordEvidence(status, counts)


def _decision(record: dict[str, Any], run_id: str | None) -> tuple[str, str | None]:
    """The outcome of one permission record, and the tool it lets run."""
    try:
        event = ToolPermissionEvent.model_validate(record)
    except ValueError:
        return "unevaluable", None
    if event.capsule_id != run_id:
        return "unevaluable", None
    if event.decision == "denied":
        return "failed", None
    if not event.human_approval_required and event.decision == "allowed":
        return "passed", event.tool_name
    if event.human_approval_obtained is True:
        return "passed", event.tool_name
    if event.decision == "allowed" and event.human_approval_obtained is False:
        return "failed", event.tool_name  # let through without the approval it needed
    return "unevaluable", event.tool_name


def tool_permission_signal(
    candidate: Path, run_id: str | None, verified: bool, gaps: list[str]
) -> RecordEvidence:
    """The permission decisions recorded for the run's tools.

    A decision names a tool, not a call, so ``missing`` is a lower bound: the calls of a
    tool that ran beyond the decisions that let it run.
    """
    signal = "tool permissions"
    try:
        present = []
        tally: Counter[str] = Counter()
        let_run: Counter[str] = Counter()
        for name in (TOOL_PERMISSION_EVENTS_FILE, TOOL_PERMISSION_EVENTS_LEGACY_FILE):
            found = _records(candidate, name)
            if found is None:
                continue
            present.append(name)
            tally["unevaluable"] += found[1]
            for record in found[0]:
                outcome, tool = _decision(record, run_id)
                tally[outcome] += 1
                if tool is not None:
                    let_run[tool] += 1
        calls, _ = _records(candidate, _TOOL_CALLS) or ([], 0)
        ran = Counter(str(c.get("tool_name")) for c in calls if c.get("status") != "denied")
        tally["missing"] = (ran - let_run).total()
        counts = SignalCounts(**tally)
        if not present or not (counts.passed or counts.failed or counts.unevaluable):
            return RecordEvidence("none", counts, "no permission decision is recorded")
        # The calls are part of the count, so the seal has to cover them too.
        names = (*present, _TOOL_CALLS) if calls else tuple(present)
        status = _status(candidate, names, verified, counts)
    except Exception as exc:  # noqa: BLE001 - unreadable is a gap, never a pass
        return RecordEvidence("unreadable", message=_unreadable(signal, exc, gaps))
    _note(signal, status, counts, gaps)
    return RecordEvidence(status, counts, "a decision names a tool, not one call of it")


def _stored_inputs(store: LineageStore, run_id: str) -> set[tuple[str, str | None]]:
    targets = store.provenance(run_id, "run", depth=1, edge_type="consumed")
    edges = store.edges_for_nodes(
        [node_id_for("run", run_id), *(row["node_id"] for row in targets)]
    )
    return {
        (
            node_ref_from_edge_dict(edge["target"]),
            (edge.get("facets") or {}).get("status_at_consumption"),
        )
        for edge in edges
        if edge.get("edge_type") == "consumed" and edge["source"].get("run_id") == run_id
    }


def lineage_signal(
    candidate: Path,
    run_id: str | None,
    store: LineageStore | None,
    verified: bool,
    gaps: list[str],
) -> LineageEvidence:
    """The inputs the run declared, and whether *store* holds the same ones."""
    signal = "lineage"
    try:
        found = _records(candidate, _ASSETS)
        records, unusable = found or ([], 0)
        declared: set[tuple[str, str | None]] = set()
        for record in records:
            ref, registry = record.get("asset_ref"), record.get("registry", "local")
            status = record.get("status_at_consumption")
            if (
                isinstance(ref, str) and ref and isinstance(registry, str) and registry
                and (status is None or isinstance(status, str))
            ):
                declared.add((node_ref_for_asset(registry, ref), status))
            else:
                unusable += 1  # an input that resolved to no version has no edge
        inputs = tuple(
            {"asset": ref, "status_at_use": status}
            for ref, status in sorted(declared, key=lambda item: (item[0], item[1] or ""))
        )
        if store is None or run_id is None:
            message = "no lineage store or no run id was given"
            return LineageEvidence("not_checked", None, inputs, message)
        stored = _stored_inputs(store, run_id)
        if found is None and not stored:
            return LineageEvidence("none", message="no input is declared")
        counts = SignalCounts(
            passed=len(declared & stored),
            failed=len(stored - declared),
            unevaluable=unusable,
            missing=len(declared - stored),
        )
        status_now = _status(candidate, (_ASSETS,) if found else (), verified, counts)
    except Exception as exc:  # noqa: BLE001 - unreadable is a gap, never a pass
        return LineageEvidence("unreadable", message=_unreadable(signal, exc, gaps))
    _note(signal, status_now, counts, gaps)
    return LineageEvidence(status_now, counts, inputs, "only declared inputs are recorded")
