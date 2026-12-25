"""Read-only session assembly: resolve members and aggregate stats (ADR-0122).

Resolution never fails the whole command: a member whose ``capsule_ref``
cannot be located is reported ``missing``; one whose ``capsule.yaml`` no
longer matches the recorded content digest is reported ``tampered`` (the
session is never silently repaired). A ``capsule.yaml`` that is a symlink or
cannot be read can never match, so it is reported ``tampered`` too.
Everything here reads capsules; nothing writes them (one capsule, one writer).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel

from novafabric import _bounded_yaml
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_member_or_none
from novafabric.session.manifest import (
    MemberRun,
    NotACapsuleError,
    SessionManifest,
    capsule_manifest_digest,
    parse_capsule_ref,
    session_manifest_path,
)

logger = logging.getLogger(__name__)

MemberStatus = Literal["ok", "missing", "tampered"]

#: Sub-directory of an imported session holding its bundled member capsules
#: (``<session_dir>/capsules/<run_id>/``), searched last during resolution.
BUNDLED_CAPSULES_DIRNAME = "capsules"


class ResolvedMember(BaseModel):
    """One session member after locating (or failing to locate) its capsule."""

    member: MemberRun
    status: MemberStatus
    capsule_dir: str | None = None
    #: The member run's own outcome (``success``/``failure``/…), when readable.
    run_status: str | None = None
    duration_ms: int | None = None
    finished_at: str | None = None
    total_tokens: int | None = None
    #: Model calls whose record states no total; non-zero makes the total a lower bound.
    calls_without_total_tokens: int = 0
    #: Recorded ``nova.cost`` totals from the member's model calls, by currency.
    cost_by_currency: dict[str, float] | None = None
    #: Model calls with no recorded cost; non-zero makes the cost a lower bound.
    unpriced_calls: int = 0
    #: The member's model calls are present but cannot be read: its cost is unknown.
    cost_unreadable: bool = False


class SessionStats(BaseModel):
    """Aggregate view over the resolved members of one session."""

    turns: int
    resolved: int
    missing: int
    tampered: int
    total_duration_ms: int | None = None
    first_started_at: str | None = None
    last_finished_at: str | None = None
    total_tokens: int | None = None
    #: Model calls of resolved members that ``total_tokens`` leaves out.
    calls_without_total_tokens: int = 0
    cost_by_currency: dict[str, float] | None = None
    #: How many members recorded each total; fewer than ``turns`` makes it a lower bound.
    duration_reported_members: int = 0
    tokens_reported_members: int = 0
    cost_reported_members: int = 0
    #: Model calls of resolved members that no cost total includes.
    cost_unpriced_calls: int = 0
    #: Resolved members whose model calls could not be read, so no cost total has them.
    cost_unreadable_members: int = 0


def _candidate_dirs(
    member: MemberRun, session_dir: Path, capsule_base: Path | None
) -> tuple[list[Path], str]:
    path_prefix, digest = parse_capsule_ref(member.capsule_ref)
    candidates: list[Path] = []
    if path_prefix is not None:
        prefix = Path(path_prefix)
        candidates.append(prefix if prefix.is_absolute() else session_dir / prefix)
    if capsule_base is not None:
        candidates.append(capsule_base / member.run_id)
    # A session imported from a portable bundle (ADR-0122 P4) carries its
    # members next to the manifest. The digest check below still gates it.
    candidates.append(session_dir / BUNDLED_CAPSULES_DIRNAME / member.run_id)
    return candidates, digest


def _member_cost(capsule_dir: Path) -> tuple[dict[str, float], int]:
    """Sum the recorded ``nova.cost`` blocks in the member's model calls.

    Read-only over model-calls.jsonl; amounts were written at capture time
    (ADR-0066) and are never recomputed here. Unreadable lines are skipped.
    The second value counts the calls with no recorded amount.

    Raises:
        CapsuleRequiredFileError: ``model-calls.jsonl`` is present but cannot be
            read, so this member's cost is unknown rather than nothing.
    """
    totals: dict[str, float] = {}
    calls_file = capsule_dir / "model-calls.jsonl"
    unpriced = 0
    from novafabric.capture.record_roles import read_logical_model_calls

    # ADR-0305: logical calls only (transport records are wire copies).
    for record in read_logical_model_calls(calls_file, required=True):
        cost_block = record.get("nova.cost")
        if not isinstance(cost_block, dict):
            unpriced += 1
            continue
        amount = cost_block.get("amount")
        if not isinstance(amount, (int, float)) or isinstance(amount, bool):
            unpriced += 1
            continue
        currency = cost_block.get("currency")
        key = currency if isinstance(currency, str) and currency else "USD"
        totals[key] = totals.get(key, 0.0) + float(amount)
    return totals, unpriced


def _calls_without_total(capsule_dir: Path) -> int:
    """The member's model calls whose ``nova.usage`` states no ``total_tokens``."""
    from novafabric.capture.record_roles import read_logical_model_calls

    return sum(
        not isinstance(block := record.get("nova.usage"), dict)
        or type(block.get("total_tokens")) is not int
        for record in read_logical_model_calls(capsule_dir / "model-calls.jsonl", required=True)
    )


def _resolve_one(
    member: MemberRun,
    session_dir: Path,
    capsule_base: Path | None,
    locate: Callable[[MemberRun], list[Path]] | None = None,
) -> ResolvedMember:
    if locate is None:
        candidates, digest = _candidate_dirs(member, session_dir, capsule_base)
    else:
        candidates, digest = locate(member), parse_capsule_ref(member.capsule_ref)[1]
    found: Path | None = None
    matched = False
    for candidate in candidates:
        if not (candidate / "capsule.yaml").is_file():
            continue
        found = candidate
        try:
            on_disk = capsule_manifest_digest(candidate)
        except (NotACapsuleError, OSError) as exc:
            # ``is_file()`` follows a link, the digest read does not: a
            # capsule.yaml that is a link, or that cannot be read, is not the
            # file the session recorded. It is reported (``tampered`` unless a
            # later candidate matches), never raised out of the whole command.
            logger.warning("session member %s: unreadable capsule.yaml: %s", member.run_id, exc)
            continue
        if on_disk == digest:
            matched = True
            break
    if found is None:
        return ResolvedMember(member=member, status="missing")
    if not matched:
        return ResolvedMember(member=member, status="tampered", capsule_dir=str(found))

    resolved = ResolvedMember(member=member, status="ok", capsule_dir=str(found))
    try:
        capsule: dict[str, Any] = _bounded_yaml.safe_load(
            read_capsule_member_or_none(found / "capsule.yaml", operation="session view")
            or ""
        )
    except yaml.YAMLError:  # pragma: no cover - digest already matched
        return resolved
    if isinstance(capsule, dict):
        resolved.run_status = capsule.get("status")
        duration = capsule.get("duration_ms")
        if isinstance(duration, int) and not isinstance(duration, bool):
            resolved.duration_ms = duration
        finished = capsule.get("finished_at")
        if isinstance(finished, str):
            resolved.finished_at = finished
        usage = capsule.get("usage_totals")
        if isinstance(usage, dict):
            tokens = usage.get("total_tokens")
            if isinstance(tokens, int) and not isinstance(tokens, bool):
                resolved.total_tokens = tokens
    try:
        cost, resolved.unpriced_calls = _member_cost(found)
        resolved.calls_without_total_tokens = _calls_without_total(found)
    except CapsuleEntryError as exc:
        logger.warning("session member %s: model calls not read: %s", member.run_id, exc)
        resolved.cost_unreadable = True
        return resolved
    if cost:
        resolved.cost_by_currency = cost
    return resolved


def resolve_members(
    manifest: SessionManifest,
    root: Path | None = None,
    capsule_base: Path | None = None,
    *,
    locate: Callable[[MemberRun], list[Path]] | None = None,
) -> list[ResolvedMember]:
    """Locate every member capsule of *manifest*, in sequence order.

    Each ``capsule_ref`` path prefix is resolved relative to the session's
    manifest directory; a bare-digest ref (or a moved capsule) is also looked
    up as ``<capsule_base>/<run_id>``, and finally as the bundle-imported
    ``<session_dir>/capsules/<run_id>``. Missing/tampered members are reported,
    never raised.

    *locate* replaces those places, for a caller that must not follow a recorded
    location: it gives the directories that may hold a member.
    """
    session_dir = session_manifest_path(manifest.session_id, root).parent
    return [
        _resolve_one(member, session_dir, capsule_base, locate)
        for member in sorted(manifest.member_runs, key=lambda m: m.sequence)
    ]


def session_record(
    manifest: SessionManifest, resolved: list[ResolvedMember]
) -> dict[str, Any]:
    """What ``nova session show --json`` prints."""
    return {
        "session": manifest.to_json_dict(),
        "members": [r.model_dump(exclude_none=True) for r in resolved],
        "stats": session_stats(resolved).model_dump(exclude_none=True),
    }


def session_stats(resolved: list[ResolvedMember]) -> SessionStats:
    """Aggregate turns / duration / tokens / recorded cost over one session.

    Sums are over resolvable (``ok``) members only; absent per-member values
    are skipped, never counted as zero. ``total_duration_ms`` is the sum of
    member wall-clock durations (turns of a session do not overlap by
    construction, but gaps between turns are not counted).
    """
    ok = [r for r in resolved if r.status == "ok"]
    durations = [r.duration_ms for r in ok if r.duration_ms is not None]
    tokens = [r.total_tokens for r in ok if r.total_tokens is not None]
    finishes = [r.finished_at for r in ok if r.finished_at is not None]
    cost: dict[str, float] = {}
    for r in ok:
        for currency, amount in (r.cost_by_currency or {}).items():
            cost[currency] = cost.get(currency, 0.0) + amount
    starts = [r.member.started_at for r in resolved]
    return SessionStats(
        turns=len(resolved),
        resolved=len(ok),
        missing=sum(1 for r in resolved if r.status == "missing"),
        tampered=sum(1 for r in resolved if r.status == "tampered"),
        total_duration_ms=sum(durations) if durations else None,
        first_started_at=min(starts) if starts else None,
        last_finished_at=max(finishes) if finishes else None,
        total_tokens=sum(tokens) if tokens else None,
        calls_without_total_tokens=sum(r.calls_without_total_tokens for r in ok),
        cost_by_currency=cost or None,
        duration_reported_members=len(durations),
        tokens_reported_members=len(tokens),
        cost_reported_members=sum(1 for r in ok if r.cost_by_currency),
        cost_unpriced_calls=sum(r.unpriced_calls for r in ok),
        cost_unreadable_members=sum(1 for r in ok if r.cost_unreadable),
    )
