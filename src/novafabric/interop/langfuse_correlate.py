"""A derived, offline receipt of which capsules belong to which Langfuse traces (experimental).

:func:`correlate_traces` compares capsules with what was read of traces
(:class:`TraceSighting`, for example of one
:func:`~novafabric.interop.langfuse_import.read_observations`). It opens no connection, writes
nothing and adds nothing to a capsule.

A trace is named by the server, the project and the trace id. A capsule claims a trace id in
one of two ways:

* ``derived_id`` -- the ids :mod:`novafabric.interop.otlp_export` derives from its run id.
  The observation ids are derived too, so what arrived can be counted.
* ``preserved_id`` -- the id another sender chose. The OTLP import keeps it, in
  ``metadata.otlp.trace_ids``, only when asked to
  (:func:`~novafabric.otel.genai_ingest.write_ingest_capsule_finalized` with
  ``keep_trace_ids=True``). The capsule holds no observation ids and does not say which
  server the trace was on.

The states:

* ``linked`` -- one capsule claims the trace and nothing seen speaks against it;
* ``partial`` -- one capsule claims it, and observations are missing or a read stopped early;
* ``ambiguous`` -- more than one reading of the facts fits: several capsules claim the id, a
  preserved id is on several servers or projects, or the trace holds observations the
  exported run does not. Nothing is picked;
* ``orphaned`` -- no given capsule claims the trace;
* ``pending`` -- a capsule claims a trace id that no sighting has.

A link says that ids match, not that the trace is true or whole: a sender chooses its ids.
Sessions, names and times are never used to join.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

from novafabric._capsule_fs import CapsuleEntryError
from novafabric._capsule_manifest import read_capsule_manifest
from novafabric.eval.annotation_store import annotation_subject_digest
from novafabric.eval.score_store import broken_seal_message
from novafabric.otel.genai_emitter import (
    EmitLimitError,
    EmitLimits,
    StreamUnreadableError,
    emit_spans,
)

if TYPE_CHECKING:
    from novafabric.interop.langfuse_import import ObservationRead

SCHEMA_VERSION: Literal["0.1.0"] = "0.1.0"

State = Literal["pending", "linked", "partial", "ambiguous", "orphaned"]
Basis = Literal["derived_id", "preserved_id"]

#: The bounds the exporter sends within: a larger capsule was never sent whole.
_LIMITS = EmitLimits(spans=10_000, line_bytes=16 * 1024 * 1024, held_bytes=128 * 1024 * 1024)


class LangfuseCorrelationError(ValueError):
    """A capsule cannot be read, or its seal does not verify."""


@dataclass(frozen=True)
class TraceSighting:
    """One reading of one trace: a batch, a page set or a whole read."""

    #: The server read, as the caller names it, for example its base URL.
    source: str
    project_id: str
    trace_id: str
    observation_ids: tuple[str, ...]
    #: The read reached the end of its pages.
    complete: bool = True

    @classmethod
    def of(cls, source: str, read: ObservationRead) -> TraceSighting:
        """The sighting of one :class:`~novafabric.interop.langfuse_import.ObservationRead`."""
        return cls(
            source=source,
            project_id=read.project_id or "",
            trace_id=read.trace_id,
            observation_ids=tuple(o.observation_id for o in read.observations),
            complete=read.complete,
        )


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CapsuleRef(_Frozen):
    run_id: str
    digest: str
    basis: Basis


class Correlation(_Frozen):
    """See ``schemas/langfuse-correlation-v0.schema.json``."""

    schema_version: Literal["0.1.0"] = SCHEMA_VERSION
    #: Over every other field: the same facts give the same id.
    receipt_id: str
    state: State
    #: ``None`` for ``pending``: the trace was seen nowhere.
    source: str | None
    project_id: str | None
    trace_id: str
    #: How the claim was made, when exactly one capsule makes it.
    basis: Basis | None
    capsules: tuple[CapsuleRef, ...]
    observations_seen: int
    #: Counted for ``derived_id`` only; ``None``: the capsule holds no observation ids.
    observations_missing: int | None
    observations_unexpected: int | None


class CorrelationReport(_Frozen):
    correlations: tuple[Correlation, ...]


@dataclass(frozen=True)
class _Claim:
    ref: CapsuleRef
    #: The observation ids the trace should hold; ``None`` when they are not known.
    expected: frozenset[str] | None


def _claims(capsule_dir: Path) -> dict[str, _Claim]:
    """``{trace id: claim}`` of one capsule."""
    if broken := broken_seal_message(capsule_dir):
        raise LangfuseCorrelationError(broken)
    try:
        manifest = read_capsule_manifest(capsule_dir, operation="langfuse-correlate")
        if manifest is None:
            raise LangfuseCorrelationError(f"{capsule_dir} is not a capsule: no manifest")
        digest = annotation_subject_digest(capsule_dir)
        # The spans the exporter sends for this capsule, with the ids it derives for them.
        spans = emit_spans(capsule_dir, capture_content=False, limits=_LIMITS)
    except LangfuseCorrelationError:
        raise
    except (
        OSError, CapsuleEntryError, EmitLimitError, StreamUnreadableError, ValueError
    ) as exc:
        raise LangfuseCorrelationError(f"cannot read capsule {capsule_dir}: {exc}") from exc
    run_id = str(manifest.data.get("run_id"))
    metadata = manifest.data.get("metadata")
    kept = metadata.get("otlp.trace_ids") if isinstance(metadata, dict) else None
    preserved = kept.split(",") if isinstance(kept, str) and kept else []
    claims = {
        trace_id: _Claim(
            CapsuleRef(run_id=run_id, digest=digest, basis="preserved_id"), expected=None
        )
        for trace_id in preserved
    }
    claims[spans[0]["traceId"]] = _Claim(
        CapsuleRef(run_id=run_id, digest=digest, basis="derived_id"),
        expected=frozenset(span["spanId"] for span in spans),
    )
    return claims


def _correlation(
    state: State,
    trace_id: str,
    claims: list[_Claim],
    *,
    source: str | None = None,
    project_id: str | None = None,
    seen: int = 0,
    missing: int | None = None,
    unexpected: int | None = None,
) -> Correlation:
    body = {
        "state": state,
        "source": source,
        "project_id": project_id,
        "trace_id": trace_id,
        "basis": claims[0].ref.basis if len(claims) == 1 else None,
        "capsules": tuple(sorted((c.ref for c in claims), key=lambda r: (r.run_id, r.digest))),
        "observations_seen": seen,
        "observations_missing": missing,
        "observations_unexpected": unexpected,
    }
    draft = Correlation(receipt_id="", **body)  # type: ignore[arg-type]
    canonical = json.dumps(
        draft.model_dump(mode="json", exclude={"receipt_id"}), sort_keys=True, separators=(",", ":")
    )
    digest = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    return draft.model_copy(update={"receipt_id": digest})


def correlate_traces(
    capsules: Iterable[str | Path], sightings: Iterable[TraceSighting]
) -> CorrelationReport:
    """Which of *capsules* belongs to which trace of *sightings*. Writes nothing.

    Sightings of one trace of one project of one server are put together, so a trace read
    in batches, or read twice, is one entry.

    Raises:
        LangfuseCorrelationError: a capsule that cannot be read or whose seal does not verify.
    """
    claimed: dict[str, dict[tuple[str, str], _Claim]] = {}
    for capsule in capsules:
        for trace_id, claim in _claims(Path(capsule)).items():
            claimed.setdefault(trace_id, {})[claim.ref.run_id, claim.ref.digest] = claim

    observed: dict[tuple[str, str, str], tuple[set[str], list[bool]]] = {}
    for sighting in sightings:
        key = (sighting.trace_id, sighting.source, sighting.project_id)
        ids, complete = observed.setdefault(key, (set(), []))
        ids.update(sighting.observation_ids)
        complete.append(sighting.complete)
    places: dict[str, int] = {}
    for trace_id, _, _ in observed:
        places[trace_id] = places.get(trace_id, 0) + 1

    found = []
    for (trace_id, source, project_id), (ids, complete) in observed.items():
        claims = list(claimed.get(trace_id, {}).values())
        missing = unexpected = None
        state: State
        if not claims:
            state = "orphaned"
        elif len(claims) > 1:
            state = "ambiguous"
        elif claims[0].expected is None:
            state = (
                "ambiguous" if places[trace_id] > 1
                else "linked" if any(complete) else "partial"
            )
        else:
            missing = len(claims[0].expected - ids)
            unexpected = len(ids - claims[0].expected)
            state = (
                "ambiguous" if unexpected
                # A read that stopped early may have left unexpected observations unread.
                else "partial" if missing or not any(complete) else "linked"
            )
        found.append(_correlation(
            state, trace_id, claims, source=source, project_id=project_id,
            seen=len(ids), missing=missing, unexpected=unexpected,
        ))

    seen_runs = {
        (ref.run_id, ref.digest) for correlation in found for ref in correlation.capsules
    }
    for trace_id, claimants in claimed.items():
        if trace_id in places:
            continue
        # The derived id of a run that is linked by its own id is not waited for.
        waiting = [
            claim for key, claim in claimants.items()
            if not (claim.ref.basis == "derived_id" and key in seen_runs)
        ]
        if waiting:
            found.append(_correlation("pending", trace_id, waiting))
    return CorrelationReport(correlations=tuple(sorted(
        found, key=lambda c: (c.trace_id, c.source or "", c.project_id or "")
    )))
