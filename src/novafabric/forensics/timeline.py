"""Forensic timeline — a deterministic view over an incident's evidence records (ADR-0155 D1).

`merge_timeline` folds an incident's evidence records (runs, sessions, lineage neighbours) into one
**deterministically ordered** :class:`ForensicsTimeline`, ordered on ``(UTC instant, ts,
source_capsule, seq)`` so that re-running over the same sealed inputs is **byte-identical**.
Evidence that could not be reconstructed is recorded in ``gaps`` (deduped + sorted) rather than
raising — the timeline is fail-open, per the ADR ("records missing evidence as gaps rather than
raising"). A record whose own ``ts`` names no instant is refused, not ordered by guesswork.

This is the pure deterministic merge core. It orders the records a caller supplies and opens no
capsule: it cannot tell a record collected from sealed evidence from one written by hand. The
optional ``source_checks`` (``forensics/source_check.py``) say which cited capsules were
verified. The incident → session → lineage *collector* that gathers those records (composing the
shipped incident store, session view, and lineage read API) is a documented follow-on slice.

Ordering note: ``ts`` must be a timezone-aware ISO-8601 timestamp (``Z`` or an explicit offset);
a naive or unparsable ``ts`` is refused with a ``ValueError``. Events are ordered by the UTC
instant ``ts`` denotes, not by the string: as strings, ``10:00:00.5Z`` sorts before
``10:00:00Z`` and a ``+02:00`` offset sorts by its local clock time. The ``ts`` string is kept
verbatim in the output and breaks ties between equal instants (``Z`` vs ``+00:00``), so the
order stays total and re-runs stay byte-identical.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, field_validator

from novafabric.forensics.source_check import SourceCheck


def parse_instant(ts: str) -> datetime:
    """Return the UTC instant of a timezone-aware ISO-8601 ``ts``.

    Raises ``ValueError`` when ``ts`` is not ISO-8601 or carries no timezone offset: a naive
    timestamp names no instant, so it cannot be placed on a timeline with other sources.
    """
    try:
        parsed = datetime.fromisoformat(ts)
    except ValueError as exc:
        raise ValueError(f"ts {ts!r} is not an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(
            f"ts {ts!r} has no timezone offset; give it as UTC ('Z') or with an explicit offset"
        )
    return parsed.astimezone(timezone.utc)


class TimelineEvent(BaseModel):
    ts: str  # sealed timezone-aware ISO-8601 timestamp, kept verbatim (never the system clock)
    source_capsule: str  # the sealed capsule this event was reconstructed from
    seq: int  # per-capsule sequence, the final tie-breaker
    kind: str  # e.g. "run" | "session" | "lineage-edge"
    detail: str | None = None  # a reference/summary — never a raw value or PII

    @field_validator("ts")
    @classmethod
    def _ts_is_timezone_aware(cls, value: str) -> str:
        parse_instant(value)
        return value


#: The compliance-honesty line the NF-231-240 spec makes normative: "every
#: exported artifact MUST carry the compliance-honesty line". Carried as a
#: model FIELD rather than printed only by the CLI, so it survives
#: `--json` and any downstream consumer — the same shape `export_part11.py`
#: already uses. A banner the CLI prints but the payload omits is absent
#: exactly where the artifact travels furthest from the person who ran it.
#:
#: The line must not claim more than the code checks. ``merge_timeline`` orders the records it is
#: given and opens no capsule, so the line says exactly that; a capsule is checked against its
#: seal only where ``source_checks`` reports it (see ``forensics/source_check.py``).
HONESTY_LINE: str = (
    "NovaFabric orders the event records it was given and lists the gaps it was given or "
    "could not reconstruct. A cited capsule is checked against its seal only where "
    "source_checks says so, and a verified seal does not show that a record matches the "
    "capsule's contents. It does not establish causation, attribute fault, or certify the "
    "timeline complete."
)


class ForensicsTimeline(BaseModel):
    incident_id: str
    events: list[TimelineEvent]
    gaps: list[str]  # references to evidence that could not be reconstructed (deduped, sorted)
    honesty_line: str = HONESTY_LINE
    # None = no cited capsule was checked (the records are taken as given). A list = one entry
    # per distinct source_capsule, sorted, from ``forensics.source_check.check_sources``.
    source_checks: list[SourceCheck] | None = None


def _sort_key(event: TimelineEvent) -> tuple[datetime, str, str, int]:
    return (parse_instant(event.ts), event.ts, event.source_capsule, event.seq)


def merge_timeline(
    incident_id: str,
    records: Iterable[Mapping[str, Any] | TimelineEvent],
    *,
    gaps: Iterable[str] = (),
    source_checks: Iterable[SourceCheck] | None = None,
) -> ForensicsTimeline:
    """Merge evidence ``records`` into a deterministically ordered :class:`ForensicsTimeline`.

    Records may be mappings or :class:`TimelineEvent` objects. The result is ordered by
    ``(UTC instant of ts, ts, source_capsule, seq)`` — a chronological total order that makes
    re-runs byte-identical — and ``gaps`` are deduplicated and sorted for the same reason.
    Raises ``ValueError`` (a pydantic ``ValidationError``) for a record whose ``ts`` is naive or
    not ISO-8601.
    """
    events = [
        rec if isinstance(rec, TimelineEvent) else TimelineEvent.model_validate(rec)
        for rec in records
    ]
    events.sort(key=_sort_key)
    return ForensicsTimeline(
        incident_id=incident_id,
        events=events,
        gaps=sorted(set(gaps)),
        source_checks=(
            None
            if source_checks is None
            else sorted(source_checks, key=lambda check: check.capsule)
        ),
    )
