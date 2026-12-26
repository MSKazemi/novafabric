"""Failure attribution over the lineage / causal graph (ADR-0084).

Pure, read-only analysis that runs *over* the existing captured trace and the
existing lineage store. Given a failed Run Capsule it decomposes the run into
ordered steps (src-411 module decomposition), scores them with a small set of
bounded signals in a coarse pass, then in a fine pass picks the single most
likely responsible step and labels it with the :class:`AgentErrorTaxonomy`.

Research anchors:

* src-413 — *From Flat Logs to Causal Graphs* (hierarchical, coarse->fine
  attribution over a causal graph). NovaFabric *captures* the graph, so we read
  parent/child + ``delegated_to``/``spawned`` edges from the lineage store to
  bias a downstream step above its coordinator ancestor.
* src-411 — *Where LLM Agents Fail / AgentDebug* (the AgentErrorTaxonomy and the
  "earliest root-cause step" localisation).

This module writes nothing. Scores are relative ranking weights, **not**
calibrated probabilities. When no error signal is present the result is
``UNKNOWN`` with no fabricated culprit (honest under-determination).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleRequiredFileError,
    read_required_capsule_member,
    read_required_capsule_text,
)
from novafabric._record_limit import check_record_count
from novafabric.capture.record_roles import logical_model_calls

if TYPE_CHECKING:  # pragma: no cover - typing only
    from novafabric.lineage._store import LineageStore


class AgentErrorTaxonomy(str, Enum):
    """src-411 operational failure categories, plus an honest ``UNKNOWN``."""

    MEMORY = "MEMORY"
    REFLECTION = "REFLECTION"
    PLANNING = "PLANNING"
    ACTION = "ACTION"
    SYSTEM = "SYSTEM"
    UNKNOWN = "UNKNOWN"


# Keyword cues used to classify a step's failure into a taxonomy category.
# Order matters only as a deterministic tie-break: the first category whose cues
# match wins. ACTION/tool errors are very common, so SYSTEM is checked first to
# catch infrastructure faults that would otherwise look like a generic action.
_TAXONOMY_CUES: list[tuple[AgentErrorTaxonomy, tuple[str, ...]]] = [
    (
        AgentErrorTaxonomy.SYSTEM,
        (
            "nonzeroexit",
            "exit code",
            "timeout",
            "timed out",
            "oom",
            "out of memory",
            "segfault",
            "killed",
            "infrastructure",
            "runtime error",
            "connectionerror",
            "connection refused",
        ),
    ),
    (
        AgentErrorTaxonomy.PLANNING,
        (
            "plan",
            "subgoal",
            "decompos",
            "sequenc",
            "goal selection",
            "wrong order",
        ),
    ),
    (
        AgentErrorTaxonomy.MEMORY,
        (
            "memory",
            "context",
            "retriev",
            "stale",
            "forgot",
            "missing context",
            "state",
        ),
    ),
    (
        AgentErrorTaxonomy.REFLECTION,
        (
            "reflect",
            "self-critique",
            "self critique",
            "self-evaluat",
            "could not recover",
            "did not detect",
            "verify",
        ),
    ),
    (
        AgentErrorTaxonomy.ACTION,
        (
            "tool",
            "action",
            "api call",
            "http",
            "request failed",
            "malformed",
            "invalid argument",
            "rejected",
        ),
    ),
]


@dataclass
class Step:
    """One decomposed unit of a rollout (a trace span / tool call / model call)."""

    step_id: str
    ordinal: int
    name: str
    kind: str  # "span" | "tool" | "model"
    started_at: str | None
    run_id: str | None
    has_error: bool
    error_text: str
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class StepAttribution:
    step_id: str
    name: str
    kind: str
    score: float
    taxonomy: AgentErrorTaxonomy
    rationale: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "name": self.name,
            "kind": self.kind,
            "score": round(self.score, 4),
            "taxonomy": self.taxonomy.value,
            "rationale": self.rationale,
        }


@dataclass
class RunAttribution:
    run_id: str
    status: str
    responsible: StepAttribution | None
    taxonomy: AgentErrorTaxonomy
    ranked: list[StepAttribution]
    note: str
    #: Stream ref -> lines that were not a JSON object and so were not
    #: considered. Empty when every line parsed. A failing step on such a line
    #: is invisible to the ranking, so the note says so whenever this is set.
    skipped_malformed_lines: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "taxonomy": self.taxonomy.value,
            "responsible": self.responsible.as_dict() if self.responsible else None,
            "ranked": [s.as_dict() for s in self.ranked],
            "note": self.note,
            "skipped_malformed_lines": dict(self.skipped_malformed_lines),
        }


_RANKING_NOTE = (
    "Scores are relative ranking weights, not calibrated probabilities (ADR-0084)."
)


class CapsuleNotFoundError(FileNotFoundError):
    """Raised when the capsule directory or its manifest cannot be read."""


def _load_manifest(capsule_dir: Path) -> dict[str, Any]:
    """The parsed ``capsule.yaml`` of *capsule_dir*.

    Absent: :class:`CapsuleNotFoundError`. Present but unusable (a link, FIFO,
    directory) or present but not a YAML mapping (a syntax error, a list or a
    scalar, nesting too deep to parse, an integer too long to convert):
    :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`, so the CLI prints
    one ``error:`` line and exits 2 instead of a traceback. The YAML parser's
    message is not repeated, since it quotes the offending manifest text. An
    empty file is an empty manifest, as before.
    """
    manifest_text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="nova diagnose"
    )
    if manifest_text is None:
        raise CapsuleNotFoundError(f"No capsule.yaml under {capsule_dir}")
    try:
        manifest = _bounded_yaml.safe_load(manifest_text)
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark is not None else ""
        raise _unusable_manifest(
            capsule_dir, f"not valid YAML{where}: {type(exc).__name__}"
        ) from exc
    if manifest is None:
        return {}
    if not isinstance(manifest, dict):
        raise _unusable_manifest(
            capsule_dir, f"not a YAML mapping but a {type(manifest).__name__}"
        )
    return manifest


def _unusable_manifest(capsule_dir: Path, reason: str) -> CapsuleRequiredFileError:
    return CapsuleRequiredFileError(
        f"capsule.yaml in capsule {capsule_dir} is present but cannot be used "
        f"({reason}); nova diagnose refuses to produce a result without it.",
        rel="capsule.yaml",
        reason=reason,
    )


def _read_jsonl_counted(capsule_dir: Path, ref: str) -> tuple[list[dict[str, Any]], int]:
    """Records of stream *ref* plus how many non-blank lines were not a JSON object.

    *ref* comes from the manifest, so it is opened relative to the capsule and
    refused if it leaves it. A stream that is present but unusable raises
    :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`: a diagnosis never
    runs on a silently missing stream. A line that is not JSON (a write cut off
    by the crash being diagnosed, say), is nested too deep to parse, holds an
    integer too long to convert, or is JSON but not an object is skipped and
    counted, never silently dropped.
    """
    text = read_required_capsule_text(capsule_dir, ref, operation="nova diagnose")
    if text is None:
        return [], 0
    out: list[dict[str, Any]] = []
    skipped = 0
    lines = text.split("\n")
    check_record_count(lines, capsule_dir / ref)
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except (ValueError, RecursionError):  # JSONDecodeError is a ValueError
            skipped += 1
            continue
        if isinstance(rec, dict):
            out.append(rec)
        else:
            skipped += 1
    return out, skipped


def _read_jsonl(capsule_dir: Path, ref: str) -> list[dict[str, Any]]:
    """Records of stream *ref* in *capsule_dir*; ``[]`` only when it is absent.

    See :func:`_read_jsonl_counted`, which also reports the skipped lines.
    """
    return _read_jsonl_counted(capsule_dir, ref)[0]


def _skipped_note(skipped: dict[str, int]) -> str:
    """One sentence naming the streams with unparseable lines; ``""`` if none."""
    if not skipped:
        return ""
    parts = ", ".join(f"{count} in {ref}" for ref, count in skipped.items())
    total = sum(skipped.values())
    return (
        f"{total} malformed line(s) ({parts}) could not be parsed and were not "
        "considered; a failing step on one of them is not in this ranking."
    )


def _error_text(rec: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("error", "exception", "message", "type", "name", "tool_name"):
        val = rec.get(key)
        if isinstance(val, str):
            parts.append(val)
        elif isinstance(val, dict):
            for sub in ("type", "message"):
                sv = val.get(sub)
                if isinstance(sv, str):
                    parts.append(sv)
    attrs = rec.get("attributes")
    if isinstance(attrs, dict):
        ec = attrs.get("exit_code")
        if isinstance(ec, int) and ec != 0:
            parts.append(f"exit code {ec}")
    return " ".join(parts)


def _has_error(rec: dict[str, Any]) -> bool:
    status = rec.get("status")
    if isinstance(status, str) and status.lower() in {"error", "failure", "failed"}:
        return True
    if rec.get("error") or rec.get("exception"):
        return True
    if rec.get("traceback_ref"):
        return True
    attrs = rec.get("attributes")
    if isinstance(attrs, dict):
        ec = attrs.get("exit_code")
        if isinstance(ec, int) and ec != 0:
            return True
    return False


def _classify(error_text: str, name: str) -> AgentErrorTaxonomy:
    haystack = f"{error_text} {name}".lower()
    if not haystack.strip():
        return AgentErrorTaxonomy.UNKNOWN
    for category, cues in _TAXONOMY_CUES:
        if any(cue in haystack for cue in cues):
            return category
    return AgentErrorTaxonomy.UNKNOWN


def record_step_id(rec: dict[str, Any]) -> Any:
    """The identifier a stream record carries, whichever stream wrote it.

    Real model-call records carry ``model_call_id`` (every SDK and wire hook writes it)
    and no ``span_id``/``id``/``call_id``; looking only for those gave every model step
    the synthetic id ``model-<n>``, which the intervention lookup then never found
    (review misc-2-03). Shared with :mod:`novafabric.diagnose.verify`, so the id a step is
    given and the id it is looked up by cannot disagree.
    """
    return (
        rec.get("span_id")
        or rec.get("id")
        or rec.get("call_id")
        or rec.get("model_call_id")
    )


def _parent_span_id(rec: dict[str, Any]) -> str | None:
    """The parent span id a record names, under any of its spellings; else ``None``."""
    for key in ("parent_span_id", "parent_id", "parentSpanId"):
        val = rec.get(key)
        if isinstance(val, str) and val:
            return val
    return None


def _is_run_root(step: Step, root_id: str) -> bool:
    return step.kind == "span" and step.step_id == root_id


def outcome_root_to_drop(manifest: dict[str, Any], steps: list[Step]) -> str | None:
    """The run's own root span id, when it must be left out of attribution; else ``None``.

    Every capture path (``nova capture``, the SDK agent, each adapter) writes one
    trace span for the whole run, records its id as the manifest's
    ``trace_root_span_id``, gives it no parent, starts it when the run starts and
    marks it ``error`` whenever the run fails. That span is the run's *outcome*,
    not a step: ranked, it took the earliest-error bias and outranked the tool or
    model call that actually failed, and in the causal graph it hid every call
    hooked under it (they carry its id as ``parent_span_id``).

    It is identified by structure only (the manifest's root id, kind ``span``, no
    parent), never by name. It is dropped only while it errors **and** some other
    step errors too; when it is the only error it stays the answer. A capsule
    whose manifest records no root id is ranked as before.
    """
    root_id = manifest.get("trace_root_span_id")
    if not isinstance(root_id, str) or not root_id:
        return None
    roots = [s for s in steps if _is_run_root(s, root_id)]
    if not roots or any(_parent_span_id(s.raw) is not None for s in roots):
        return None
    if not any(s.has_error for s in roots):
        return None
    if not any(s.has_error for s in steps if not _is_run_root(s, root_id)):
        return None
    return root_id


def _load_steps(
    capsule_dir: Path,
    manifest: dict[str, Any],
    skipped: dict[str, int] | None = None,
) -> list[Step]:
    """Decompose the run into ordered steps from trace + tool + model streams.

    When *skipped* is given, the number of malformed lines of each stream that
    had any is added to it, keyed by the stream's ref.
    """
    steps: list[Step] = []
    ordinal = 0
    sources = [
        (manifest.get("trace_ref", "trace.jsonl"), "span"),
        (manifest.get("tool_calls_ref", "tool-calls.jsonl"), "tool"),
        (manifest.get("model_calls_ref", "model-calls.jsonl"), "model"),
    ]
    for ref, kind in sources:
        if not isinstance(ref, str):
            continue
        records, n_skipped = _read_jsonl_counted(capsule_dir, ref)
        if n_skipped and skipped is not None:
            skipped[ref] = skipped.get(ref, 0) + n_skipped
        if kind == "model":
            # ADR-0305: a transport record is a wire attempt, not a step.
            records = logical_model_calls(records)
        for rec in records:
            sid = record_step_id(rec)
            step_id = str(sid) if sid is not None else f"{kind}-{ordinal}"
            name = str(
                rec.get("name")
                or rec.get("tool_name")
                or rec.get("model")
                or rec.get("gen_ai.request.model")
                or rec.get("gen_ai.response.model")
                or kind
            )
            # Schema: both are strings. Anything else (an epoch number, a
            # list) made the sort below and the downstream-run lookup raise
            # TypeError, so it counts as absent.
            started_at = rec.get("started_at")
            step_run_id = rec.get("run_id")
            steps.append(
                Step(
                    step_id=step_id,
                    ordinal=ordinal,
                    name=name,
                    kind=kind,
                    started_at=started_at if isinstance(started_at, str) else None,
                    run_id=step_run_id if isinstance(step_run_id, str) else None,
                    has_error=_has_error(rec),
                    error_text=_error_text(rec),
                    raw=rec,
                )
            )
            ordinal += 1
    # Order by start time when available, falling back to discovery ordinal.
    steps.sort(key=lambda s: (s.started_at or "", s.ordinal))
    # Re-stamp ordinals to reflect the sorted rollout order (earliest-first).
    for i, step in enumerate(steps):
        step.ordinal = i
    return steps


def _downstream_run_ids(
    run_id: str, lineage_store: LineageStore | None
) -> set[str]:
    """Run ids reachable downstream of *run_id* via ``delegated_to``/``spawned``.

    Used for the src-413 causal-depth bias: a step that belongs to a downstream
    (delegated/spawned) run is a more proximate cause than its coordinator
    ancestor. Absent a lineage store or edges, returns an empty set and the bias
    term is zero (flat-trace attribution still works — self-contained).
    """
    if lineage_store is None:
        return set()
    downstream: set[str] = set()
    for edge_type in ("delegated_to", "spawned", "contains"):
        try:
            rows = lineage_store.provenance(run_id, kind="run", edge_type=edge_type)
        except Exception:  # pragma: no cover - defensive: never fail the analysis
            continue
        for row in rows:
            if row.get("kind") == "run" and row.get("ref"):
                downstream.add(str(row["ref"]))
    return downstream


def attribute_failure(
    capsule_dir: Path,
    lineage_store: LineageStore | None = None,
) -> RunAttribution:
    """Attribute a failed run to its most likely responsible step.

    Reads ``capsule.yaml`` plus the trace / tool-call / model-call streams under
    *capsule_dir*; optionally consults *lineage_store* for causal-depth bias.
    Pure and read-only. See ADR-0084 for the algorithm.
    """
    capsule_dir = Path(capsule_dir)
    # Absent: CapsuleNotFoundError. Present but unusable or not a YAML mapping:
    # CapsuleRequiredFileError. Never a verdict on an unreadable manifest.
    manifest = _load_manifest(capsule_dir)
    from novafabric.registry.runs_cache import run_id_of  # noqa: PLC0415

    run_id = run_id_of(manifest, capsule_dir.name)
    status = str(manifest.get("status", "unknown"))

    skipped: dict[str, int] = {}
    steps = _load_steps(capsule_dir, manifest, skipped)
    skipped_note = _skipped_note(skipped)
    downstream = _downstream_run_ids(run_id, lineage_store)

    # The run's own root span records the outcome, not a step: left out while
    # another step errors, kept when it is the only error (ADR-0084, A27).
    dropped_root = outcome_root_to_drop(manifest, steps)
    erroring = [
        s
        for s in steps
        if s.has_error and not (dropped_root is not None and _is_run_root(s, dropped_root))
    ]
    n_err = len(erroring)

    # --- Coarse pass: score every step with bounded, additive signals. -------
    candidates: list[StepAttribution] = []
    for step in erroring:
        score = 1.0  # base weight for any hard error signal

        # Earliest-failure bias (src-411): earlier errors are likelier root
        # causes; decay linearly with position among erroring steps.
        err_rank = sorted(s.ordinal for s in erroring).index(step.ordinal)
        if n_err > 1:
            score += 0.5 * (1.0 - err_rank / (n_err - 1))

        # Causal-depth bias (src-413): a downstream/delegated step is a more
        # proximate cause than its coordinator ancestor.
        if step.run_id and step.run_id in downstream:
            score += 0.75

        taxonomy = _classify(step.error_text, step.name)
        rationale = (
            f"error signal on {step.kind} step '{step.name}'"
            f"; rollout position {step.ordinal}"
        )
        if step.run_id and step.run_id in downstream:
            rationale += "; downstream (delegated/spawned) of the coordinator"
        candidates.append(
            StepAttribution(
                step_id=step.step_id,
                name=step.name,
                kind=step.kind,
                score=score,
                taxonomy=taxonomy,
                rationale=rationale,
            )
        )

    # Fall back to the run-level error block when no per-step error was found
    # but the manifest reports a failure (e.g. a bare non-zero exit).
    run_error = manifest.get("error")
    if not candidates and isinstance(run_error, dict):
        err_text = _error_text(run_error)
        taxonomy = _classify(err_text, str(run_error.get("type", "")))
        candidates.append(
            StepAttribution(
                step_id="<run>",
                name=str(run_error.get("type", "run")),
                kind="run",
                score=1.0,
                taxonomy=taxonomy,
                rationale="run-level error block; no per-step error signal found",
            )
        )

    # --- Fine pass: rank, then choose the single responsible step. -----------
    # Rank by score desc, then earliest-first via the original step ordinal.
    ordinal_of = {s.step_id: s.ordinal for s in steps}
    candidates.sort(key=lambda c: (-c.score, ordinal_of.get(c.step_id, 1 << 30)))

    if not candidates:
        where = "in the lines that could be parsed" if skipped else "in capsule"
        return RunAttribution(
            run_id=run_id,
            status=status,
            responsible=None,
            taxonomy=AgentErrorTaxonomy.UNKNOWN,
            ranked=[],
            note=" ".join(
                part
                for part in (
                    f"No error signal found {where}; cannot attribute a culprit.",
                    skipped_note,
                    _RANKING_NOTE,
                )
                if part
            ),
            skipped_malformed_lines=skipped,
        )

    root_note = (
        f"The run's root span '{dropped_root}' also reports the failure; it records "
        "the run's outcome, so it is left out while another step has an error."
        if dropped_root is not None
        else ""
    )
    responsible = candidates[0]
    return RunAttribution(
        run_id=run_id,
        status=status,
        responsible=responsible,
        taxonomy=responsible.taxonomy,
        ranked=candidates,
        note=" ".join(part for part in (_RANKING_NOTE, root_note, skipped_note) if part),
        skipped_malformed_lines=skipped,
    )
