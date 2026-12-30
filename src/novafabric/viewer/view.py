"""``CapsuleView`` summary projection (ADR-0140 P1).

Builds the bounded, non-sensitive summary document embedded in the shareable
single-file HTML viewer. The projection copies **only** fields the capsule
already exposes (``capsule.yaml``, ``model-calls.jsonl``, ``tool-calls.jsonl``,
``scores.jsonl``, ``lineage.jsonl``) — it never adds content the capsule does
not carry, never reads tool arguments/results or message bodies, and preserves
redaction markers verbatim (ADR-0140 D2/D3; ADR-0009). There is no un-redact
path and no ``--show-secrets`` flag.

Wire contract: ``schemas/capsule-view.schema.json`` (``schema_version 0.1.0``);
spec: ``the private design/spec/capsule-viewer-v0.md``.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version
from pathlib import Path
from typing import Any

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_text
from novafabric._decode_error import without_document
from novafabric._lines import split_lines
from novafabric.capture.record_roles import logical_model_calls
from novafabric.cost.pricing_catalog import measured_tokens
from novafabric.eval.score_store import broken_seal_message, score_store, stored_score_keys
from novafabric.eval.scores import SCORES_FILENAME, ScoreSource, is_imported
from novafabric.lineage._types import node_ref_from_edge_dict
from novafabric.registry.runs_cache import run_id_of

_OPERATION = "nova export --html"

#: ``CapsuleView.schema_version`` — tracks ``schemas/capsule-view.schema.json``.
CAPSULE_VIEW_SCHEMA_VERSION = "0.1.0"

_VERIFY_NOTE = (
    "Summary view — not the signed Evidence Bundle. "
    "Run `nova verify <capsule-dir>` for real verification."
)


class CapsuleViewError(ValueError):
    """``capsule.yaml`` is present but is not UTF-8 YAML."""


@dataclass
class CapsuleViewResult:
    """A built ``CapsuleView`` plus any per-section skip warnings.

    ``warnings`` lists sections that were unreadable and therefore skipped
    (the export is read-only and non-blocking per ADR-0140 D6 — a partially
    readable capsule still produces a file). ``skipped`` names those section
    files, so a renderer never shows one as "none recorded".
    """

    view: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _generator_version() -> str:
    try:
        return _dist_version("novafabric")
    except PackageNotFoundError:  # pragma: no cover - packaging edge
        return "0.0.0"


def _int_or_none(value: Any) -> int | None:
    """Coerce a capsule-recorded numeric field to ``int | None`` (bools are not counts)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        # json.loads accepts NaN and Infinity; neither is a count.
        return round(value) if math.isfinite(value) else None
    return None


def _read_jsonl(capsule_dir: Path, filename: str) -> list[dict[str, Any]]:
    """Parse a capsule JSONL file; ``[]`` if absent; ``ValueError`` on an unparseable line.

    Opened without following a link (:mod:`novafabric._capsule_fs`): a linked,
    FIFO or device section raises :class:`CapsuleEntryError`, which the caller
    turns into a skipped-section warning, so its target never reaches the HTML.
    """
    try:
        text = read_capsule_text(capsule_dir, filename, operation=_OPERATION)
    except FileNotFoundError:
        return []
    records: list[dict[str, Any]] = []
    path = capsule_dir / filename
    for line_no, raw in enumerate(split_lines(text), start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}:{line_no}: invalid JSON: {exc}") from exc
        if isinstance(record, dict):
            records.append(record)
    return records


def _model_call_row(record: dict[str, Any]) -> dict[str, Any]:
    model = record.get("gen_ai.response.model") or record.get("gen_ai.request.model")
    input_tokens, output_tokens = measured_tokens(record)
    return {
        "model_call_id": str(record.get("model_call_id", "")),
        "model": str(model) if model else "unknown",
        "status": str(record.get("status", "unknown")),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "latency_ms": _int_or_none(record.get("duration_ms")),
    }


def _tool_call_row(record: dict[str, Any]) -> dict[str, Any]:
    duration = record.get("duration_ms")
    if duration is None:
        duration = record.get("latency_ms")
    return {
        "tool_call_id": str(record.get("tool_call_id", "")),
        "tool_name": str(record.get("tool_name", "unknown")),
        "mutation_class": str(record.get("mutation_class", "unknown")),
        "status": str(record.get("status", "unknown")),
        "duration_ms": _int_or_none(duration),
    }


def _score_row(record: dict[str, Any]) -> dict[str, Any]:
    value = record.get("value")
    numeric: float | None = None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:  # an integer too large for a float
            number = math.inf
        # NaN/Infinity would make the embedded JSON block invalid.
        numeric = number if math.isfinite(number) else None
    row: dict[str, Any] = {"suite": str(record.get("name", "unknown")), "value": numeric}
    if is_imported(record.get("external_ref"), record.get("evaluator_id")):
        # ``source`` is the other tool's word, so it is never shown without ``imported``.
        row["imported"] = True
        source = record.get("source")
        if isinstance(source, str) and source in {s.value for s in ScoreSource}:
            row["source"] = source
    return row


def _effective_score_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*records* without every one a correction ``supersedes`` (ADR-0119).

    The rule of :func:`novafabric.eval.scores.effective_scores`, applied to raw
    records so a score row without a ``score_id`` is still shown.
    """
    superseded = {s for r in records if isinstance(s := r.get("supersedes"), str)}
    return [
        r
        for r in records
        if r.get("withdrawn") is not True
        and not (isinstance(score_id := r.get("score_id"), str) and score_id in superseded)
    ]


def _node_label(endpoint: Any) -> str:
    """The reference shown for one lineage edge endpoint, never the endpoint itself.

    Captured edges carry an object (``schemas/lineage-edge.schema.json``); its
    reference is the one the lineage graph keys the node on. A string endpoint
    is already a reference.
    """
    if isinstance(endpoint, str):
        return endpoint
    if not isinstance(endpoint, dict):
        return "unknown"
    kind = endpoint.get("kind")
    ref: Any
    if kind in ("run", "asset") or (
        kind == "artifact" and isinstance(endpoint.get("artifact_ref"), dict)
    ):
        ref = node_ref_from_edge_dict(endpoint)
    else:
        # The graph's fallback for other kinds is the whole object.
        ref = endpoint.get("ref")
    if isinstance(ref, str) and ref:
        return ref
    return f"{kind}:unknown" if isinstance(kind, str) else "unknown"


def _lineage_refs(records: list[dict[str, Any]]) -> dict[str, Any]:
    nodes: list[str] = []
    edges: list[dict[str, str]] = []
    for record in records:
        source = _node_label(record.get("source"))
        target = _node_label(record.get("target"))
        for node in (source, target):
            if node not in nodes:
                nodes.append(node)
        edge_type = str(record.get("edge_type", "unknown"))
        edges.append({"from": source, "to": target, "type": edge_type})
    return {"nodes": nodes, "edges": edges}


def _load_manifest(capsule_dir: Path) -> dict[str, Any] | None:
    """The manifest mapping, or ``None`` when ``capsule.yaml`` holds something else."""
    if not capsule_dir.exists():
        raise FileNotFoundError(f"capsule directory not found: {capsule_dir}")
    if not capsule_dir.is_dir():
        raise NotADirectoryError(f"not a capsule directory: {capsule_dir}")
    try:
        text = read_capsule_text(capsule_dir, "capsule.yaml", operation=_OPERATION)
    except FileNotFoundError:
        raise FileNotFoundError(f"capsule.yaml not found in {capsule_dir}") from None
    except UnicodeDecodeError as exc:
        raise CapsuleViewError(
            f"capsule.yaml in {capsule_dir} is not UTF-8 text"
        ) from without_document(exc)
    try:
        loaded = _bounded_yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise CapsuleViewError(f"capsule.yaml in {capsule_dir} is not valid YAML") from exc
    return loaded if isinstance(loaded, dict) else None


def build_capsule_view(capsule_dir: str | Path, *, title: str | None = None) -> CapsuleViewResult:
    """Project *capsule_dir* into a ``CapsuleView`` dict (plus skip warnings).

    Raises ``FileNotFoundError`` / ``NotADirectoryError`` when the capsule (or
    its ``capsule.yaml``) is missing, and :class:`CapsuleViewError` when
    ``capsule.yaml`` is not UTF-8 YAML. Unreadable *section* files (bad JSONL),
    and a ``capsule.yaml`` that is not a mapping, are skipped with a warning
    instead — the view is still produced.
    """
    capsule_dir = Path(capsule_dir)
    manifest = _load_manifest(capsule_dir)
    warnings: list[str] = []
    skipped: list[str] = []
    if manifest is None:
        warnings.append("capsule.yaml is not a mapping — capsule header not read")
        manifest = {}

    header: dict[str, Any] = {
        "run_id": run_id_of(manifest, capsule_dir.name),
        "capture_mode": str(manifest.get("capture_mode", "unknown")),
        "started_at": str(manifest.get("created_at", "")),
        "finished_at": str(manifest.get("finished_at", "")),
    }
    # Optional header fields: projected only when the capsule carries them (D2).
    metadata = manifest.get("metadata")
    agent_id = manifest.get("agent_id")
    if agent_id is None and isinstance(metadata, dict):
        agent_id = metadata.get("agent_id")
    if agent_id is not None:
        header["agent_id"] = str(agent_id)
    if manifest.get("capsule_hash") is not None:
        header["capsule_hash"] = str(manifest["capsule_hash"])

    def _section(filename: str) -> list[dict[str, Any]]:
        try:
            return _read_jsonl(capsule_dir, filename)
        except CapsuleEntryError as exc:
            # A link, FIFO or device is never followed: say so, keep the rest.
            warnings.append(f"{filename} not read — section skipped ({exc})")
            skipped.append(filename)
            return []
        except (ValueError, OSError) as exc:
            warnings.append(f"{filename} unreadable — section skipped ({exc})")
            skipped.append(filename)
            return []

    def _scores() -> list[dict[str, Any]]:
        records = _section(SCORES_FILENAME)
        store = score_store()
        for key in stored_score_keys(capsule_dir):
            try:
                records += [s.model_dump(mode="json", exclude_none=True) for s in store.read(key)]
            except (ValueError, OSError) as exc:
                warnings.append(f"stored scores unreadable — left out ({exc})")
        return records

    view: dict[str, Any] = {
        "schema_version": CAPSULE_VIEW_SCHEMA_VERSION,
        "generator": {"name": "novafabric", "version": _generator_version()},
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "capsule": header,
        # ADR-0305: one row per logical call (transport records are wire copies).
        "model_calls": [
            _model_call_row(r) for r in logical_model_calls(_section("model-calls.jsonl"))
        ],
        "tool_calls": [_tool_call_row(r) for r in _section("tool-calls.jsonl")],
        "scores": [
            _score_row(r) for r in _effective_score_records(_scores())
        ],
        "lineage_refs": _lineage_refs(_section("lineage.jsonl")),
    }
    if title is not None:
        view["title"] = title
    notes = _VERIFY_NOTE
    if warnings:
        notes += " Skipped sections: " + "; ".join(warnings)
    broken = broken_seal_message(capsule_dir)
    if broken is not None:  # what was read is shown, and never as sound evidence
        warnings.append(f"seal_invalid: {broken}")
        notes += f" seal_invalid: {broken}."
    view["notes"] = notes
    return CapsuleViewResult(view=view, warnings=warnings, skipped=skipped)
