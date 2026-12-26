"""Offline score/cost/latency trend reports over local capsules (ADR-0131).

Computes a time- or asset-bucketed series of **one** metric (``cost``,
``score:<name>``, or ``latency``) over a local capsule directory and shapes
it into the canonical ``TrendReport`` JSON (``schemas/trend-report.schema.json``,
spec ``the private design/spec/trend-report-v0.md``). Status: **experimental**.

Design invariants (ADR-0131 D1–D6):

- **Runs on ADR-0129, not a new engine** — capsule extraction is the ADR-0129
  indexer (single definition of each metric), filtering is the ADR-0129
  derived in-memory index with bound parameters, and a saved view (ADR-0130)
  supplies only the ``where`` capsule selector.
- **Gaps are evidence** — a time bucket with no matching capsules is emitted
  with ``value: null`` / ``n: 0``, never dropped.
- **Non-blocking, read-only, offline** — an unreadable capsule, a capsule
  missing the metric, or an unresolvable cost currency is counted in
  ``skipped_count`` (with a warning) and never aborts the report. Nothing is
  written to the capsule directory; no server, no network.
- **Snapshot, not a monitor** — no thresholds, no polling, no notifications
  (that concern is the ADR-0136 budget gate).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version
from pathlib import Path
from typing import Any

from novafabric.eval.scores import score_caveats
from novafabric.query.engine import QueryIndex
from novafabric.query.errors import QueryParseError
from novafabric.query.executor import _aggregate_values, resolve_time_window
from novafabric.query.indexer import (
    UNUSABLE_CAPSULE_ERRORS,
    CallRow,
    IndexRows,
    ScoreRow,
    scan_capsule,
)
from novafabric.query.model import Predicate
from novafabric.query.parser import validate_query_object
from novafabric.trend.errors import TrendError, TrendUsageError
from novafabric.views.errors import ViewError
from novafabric.views.store import read_view_file, resolve_view_file

TREND_SCHEMA_VERSION = "0.1.0"

GROUP_BYS: tuple[str, ...] = ("day", "week", "asset")
LATENCY_STATS: tuple[str, ...] = ("p50", "p95", "p99", "mean")
DEFAULT_SINCE = "30d"
DEFAULT_STAT = "p95"
#: v0 report currency — recorded costs in any other currency are skipped
#: (warned), never silently converted (spec §Edge cases; ADR-0133 has no FX).
REPORT_CURRENCY = "USD"
#: Hard cap on emitted buckets — a pathological window is refused, never an
#: unbounded series (mirrors ADR-0129's MAX_GROUPS stance).
MAX_BUCKETS = 5000
#: Categorical bucket label for capsules that carry no asset dimension.
NO_ASSET_BUCKET = "(none)"

#: Mirrors the ``metric`` pattern in ``schemas/trend-report.schema.json``.
_METRIC_RE = re.compile(r"^(cost|latency|score:[A-Za-z0-9_.\-]+)\Z")
_STAT_FUNCS = {"p50": "p50", "p95": "p95", "p99": "p99", "mean": "avg"}


def _iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _generator() -> str:
    try:
        return f"nova-trend/{_dist_version('novafabric')}"
    except PackageNotFoundError:  # pragma: no cover - packaging edge
        return "nova-trend/0.0.0"


def _day_start(dt: datetime) -> datetime:
    return datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)


def _week_start(dt: datetime) -> datetime:
    monday = dt.date() - timedelta(days=dt.isocalendar()[2] - 1)
    return datetime(monday.year, monday.month, monday.day, tzinfo=timezone.utc)


def _bucket_label(group_by: str, dt: datetime) -> str:
    if group_by == "day":
        return dt.date().isoformat()
    iso = dt.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _time_buckets(
    group_by: str, since_epoch: float, until_epoch: float
) -> list[tuple[str, datetime]]:
    """All UTC calendar buckets covering ``[since, until)``, in order."""
    since_dt = datetime.fromtimestamp(since_epoch, tz=timezone.utc)
    cursor = _day_start(since_dt) if group_by == "day" else _week_start(since_dt)
    step = timedelta(days=1) if group_by == "day" else timedelta(days=7)
    buckets: list[tuple[str, datetime]] = []
    while cursor.timestamp() < until_epoch:
        if len(buckets) >= MAX_BUCKETS:
            raise TrendUsageError(
                f"the window spans more than {MAX_BUCKETS} {group_by} buckets; "
                "narrow --since (or bucket by week)"
            )
        buckets.append((_bucket_label(group_by, cursor), cursor))
        try:
            cursor += step
        except OverflowError as exc:
            raise TrendUsageError(
                f"the window reaches the last {group_by} of the calendar; use an earlier --until"
            ) from exc
    return buckets


def _scan_tolerant(
    base: Path,
    *,
    warnings: list[str],
    name_errors: bool = True,
    on_capsule: Callable[[Path], str | None] | None = None,
) -> tuple[IndexRows, int]:
    """Scan every capsule under ``base``, skipping (never aborting on) bad ones.

    Lists the same entries :func:`novafabric.query.indexer.scan_capsule_dir`
    does, so ``nova trend`` and ``nova query`` agree on which capsules exist:
    an entry that is a symbolic link is not a capsule of this store.

    Returns ``(rows, skipped)`` where ``skipped`` counts unreadable capsules.
    """
    if not base.is_dir():
        raise TrendError(f"capsule directory not found: {base}")
    calls: list[CallRow] = []
    scores: list[ScoreRow] = []
    capsule_count = 0
    skipped = 0
    for child in sorted(base.iterdir()):
        # The ADR-0129 scan rule (``scan_capsule_dir``): a linked entry is never
        # listed. It is either an alias of a capsule already scanned
        # (``latest -> 01J...``), which would count its cost and latency twice,
        # or a directory pulled in from outside ``base`` (novafabric._capsule_fs).
        if child.is_symlink() or not child.is_dir():
            continue
        if on_capsule is not None and (refused := on_capsule(child)) is not None:
            skipped += 1
            warnings.append(f"skipped capsule '{child.name}': {refused}")
            continue
        try:
            scanned = scan_capsule(child)
        except UNUSABLE_CAPSULE_ERRORS as exc:
            skipped += 1
            why = f": {exc}" if name_errors else ""
            warnings.append(f"skipped unreadable capsule '{child.name}'{why}")
            continue
        if scanned is None:
            continue
        capsule_count += 1
        capsule_calls, capsule_scores = scanned
        calls.extend(capsule_calls)
        scores.extend(capsule_scores)
    return IndexRows(calls=calls, scores=scores, capsule_count=capsule_count), skipped


def _drop_foreign_costs(
    call_rows: list[dict[str, Any]], warnings: list[str]
) -> tuple[list[dict[str, Any]], int]:
    """Leave out capsules with a cost not in :data:`REPORT_CURRENCY` (ADR-0131 D6).

    Takes the *selected* rows: a capsule outside the window or the view was never
    going to be in the report, so it is not one the report skipped.
    """
    foreign: dict[str, set[str]] = {}
    for row in call_rows:
        currency = row["cost_currency"] or REPORT_CURRENCY
        if row["cost"] is not None and currency != REPORT_CURRENCY:
            foreign.setdefault(str(row["run_id"]), set()).add(str(currency))
    for run_id, currencies in sorted(foreign.items()):
        warnings.append(
            f"skipped capsule '{run_id}': unresolvable cost currency "
            f"{', '.join(sorted(currencies))} (v0 reports {REPORT_CURRENCY} "
            "only; values are never silently converted)"
        )
    return [r for r in call_rows if str(r["run_id"]) not in foreign], len(foreign)


def _view_predicates(
    view: str,
    views_dir: Path | None,
    *,
    follow_links: bool = True,
    most: int | None = None,
    on_file: Callable[[], None] | None = None,
) -> tuple[str, tuple[Predicate, ...]]:
    """Resolve a saved view (ADR-0130) into its capsule-selection predicates.

    Only the view's ``where`` clause participates — ``--metric`` /
    ``--group-by`` / ``--since`` still parameterize the aggregation on top of
    that selection (ADR-0131 D3).
    """
    try:
        saved = read_view_file(
            resolve_view_file(
                view, views_dir, follow_links=follow_links, most=most, on_file=on_file
            )
        )
    except ViewError as exc:
        raise TrendError(str(exc)) from exc
    try:
        plan = validate_query_object(saved.query, source=f"saved view {saved.view_id!r}")
    except QueryParseError as exc:
        raise TrendError(f"saved view {saved.view_id!r} has an invalid query: {exc}") from exc
    return saved.view_id, plan.where


def _reduce(metric: str, stat: str | None, values: list[float]) -> float | None:
    if metric == "cost":
        return _aggregate_values("sum", values)
    if metric == "latency":
        return _aggregate_values(_STAT_FUNCS[stat or DEFAULT_STAT], values)
    return _aggregate_values("avg", values)  # score:<name>


def check_trend_request(
    *,
    metric: str,
    group_by: str,
    since: str | None,
    until: str | None,
    stat: str | None,
    now: datetime,
) -> tuple[float | None, float, str | None, str, list[tuple[str, datetime]]]:
    """Refuse a request that no capsule could answer; give its window and buckets.

    Raises:
        TrendUsageError: the metric, the grouping, the statistic or the window.
    """
    if not _METRIC_RE.match(metric):
        raise TrendUsageError(
            f"unknown metric {metric!r}; expected cost, latency, or score:<name>"
        )
    if group_by not in GROUP_BYS:
        raise TrendUsageError(
            f"unknown group-by {group_by!r}; expected one of {', '.join(GROUP_BYS)}"
        )
    if stat is not None and metric != "latency":
        raise TrendUsageError("--stat is only valid with --metric latency")
    if stat is not None and stat not in LATENCY_STATS:
        raise TrendUsageError(
            f"unknown stat {stat!r}; expected one of {', '.join(LATENCY_STATS)}"
        )
    try:
        since_epoch, until_epoch, since_iso, until_iso = resolve_time_window(
            since or DEFAULT_SINCE, until, now
        )
    except QueryParseError as exc:
        raise TrendUsageError(str(exc)) from exc
    # An empty or inverted window can match nothing; refuse it as a usage
    # error rather than report "no capsules matched", which reads as an
    # empty store.
    if since_epoch is not None and since_epoch >= until_epoch:
        since_raw = since or DEFAULT_SINCE
        until_raw = until if until is not None else "now"
        raise TrendUsageError(
            f"--since must be before --until: --since {since_raw!r} resolves to "
            f"{since_iso}, --until {until_raw!r} resolves to {until_iso}"
        )
    time_buckets: list[tuple[str, datetime]] = []
    if group_by != "asset":
        # ``since`` always resolves (DEFAULT_SINCE applies when omitted);
        # a pathological window is refused here, before any capsule is read.
        assert since_epoch is not None
        time_buckets = _time_buckets(group_by, since_epoch, until_epoch)
    return since_epoch, until_epoch, since_iso, until_iso, time_buckets


def build_trend_report(
    capsule_dir: str | Path,
    *,
    metric: str,
    group_by: str = "day",
    since: str | None = None,
    until: str | None = None,
    stat: str | None = None,
    view: str | None = None,
    views_dir: Path | None = None,
    now: datetime | None = None,
    follow_view_links: bool = True,
    name_errors: bool = True,
    on_capsule: Callable[[Path], str | None] | None = None,
    view_files_most: int | None = None,
    on_view_file: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Compute a ``TrendReport`` over a local capsule directory, offline.

    Read-only end to end. Raises :class:`TrendUsageError` for an invalid
    request (before touching any capsule) and :class:`TrendError` for runtime
    failures (missing directory, unresolvable saved view). Per-capsule
    problems never raise — they are tallied in ``skipped_count`` with a
    warning (ADR-0131 D6).

    A server passes ``follow_view_links=False``, ``name_errors=False`` (a warning then
    names a capsule and not why, which can hold a path) and *on_capsule*, which is
    called with each capsule before it is read: it may raise to stop the scan, or give
    a sentence that says why this capsule is left out. A view named by its ``name`` is
    looked for in at most *view_files_most* files, with *on_view_file* before each.
    """
    now = now or datetime.now(timezone.utc)
    since_epoch, until_epoch, since_iso, until_iso, time_buckets = check_trend_request(
        metric=metric, group_by=group_by, since=since, until=until, stat=stat, now=now
    )
    resolved_stat = (stat or DEFAULT_STAT) if metric == "latency" else None

    view_id: str | None = None
    predicates: tuple[Predicate, ...] = ()
    if view is not None:
        view_id, predicates = _view_predicates(
            view,
            views_dir,
            follow_links=follow_view_links,
            most=view_files_most,
            on_file=on_view_file,
        )

    warnings: list[str] = []
    rows, skipped = _scan_tolerant(
        Path(capsule_dir), warnings=warnings, name_errors=name_errors, on_capsule=on_capsule
    )
    index = QueryIndex.build(rows)
    try:
        call_rows = index.fetch_calls(predicates, since_epoch, until_epoch)
        score_rows = (
            index.fetch_scores(predicates, since_epoch, until_epoch)
            if metric.startswith("score:")
            else []
        )
    finally:
        index.close()
    if metric == "cost":
        call_rows, foreign = _drop_foreign_costs(call_rows, warnings)
        skipped += foreign

    # One data point per contributing row: (run_id, created_at, asset, value).
    if metric.startswith("score:"):
        score_name = metric.split(":", 1)[1]
        data = [
            (str(r["run_id"]), float(r["created_at"]), r["asset"], float(r["value"]))
            for r in score_rows
            if r["name"] == score_name
        ]
        missing_label = f"no score {score_name!r} recorded"
        # A run's score rows share its date and labels, so the run id selects the same rows.
        in_report = {point[0] for point in data}
        warnings.extend(
            score_caveats(
                (s.name, (s.run_id, s.subject), s.value, s.imported_human)
                for s in rows.scores
                if s.name == score_name and s.run_id in in_report
            )
        )
    else:
        data = [
            (str(r["run_id"]), float(r["created_at"]), r["asset"], float(r[metric]))
            for r in call_rows
            if r[metric] is not None
        ]
        missing_label = f"no {metric} recorded"

    candidates = {str(r["run_id"]) for r in call_rows}
    contributing = {run_id for run_id, _, _, _ in data}
    if metric == "cost":
        # A sum over some of a capsule's calls is a lower bound, not its cost.
        in_sum = [r for r in call_rows if str(r["run_id"]) in contributing]
        uncosted = [str(r["run_id"]) for r in in_sum if r["cost"] is None]
        if uncosted:
            warnings.append(
                f"{len(uncosted)} of {len(in_sum)} call(s) have no recorded cost, so the cost of "
                f"{len(set(uncosted))} capsule(s) is partial"
            )
    missing = candidates - contributing
    if missing:
        skipped += len(missing)
        warnings.append(f"{len(missing)} capsule(s) skipped: {missing_label}")

    series: list[dict[str, Any]] = []
    if group_by == "asset":
        grouped: dict[str, tuple[list[float], set[str]]] = {}
        for run_id, _, asset, value in data:
            label = asset if isinstance(asset, str) and asset else NO_ASSET_BUCKET
            values, run_ids = grouped.setdefault(label, ([], set()))
            values.append(value)
            run_ids.add(run_id)
        for label in sorted(grouped):
            values, run_ids = grouped[label]
            series.append(
                {
                    "bucket": label,
                    "value": _reduce(metric, resolved_stat, values),
                    "n": len(run_ids),
                    "bucket_start": None,
                }
            )
    elif candidates:
        # Spec §Edge cases: with no matching capsules at all the series is
        # empty; otherwise every calendar bucket in the window is emitted,
        # gaps included (absence is evidence).
        bucketed: dict[str, tuple[list[float], set[str]]] = {}
        for run_id, created_at, _, value in data:
            created = datetime.fromtimestamp(created_at, tz=timezone.utc)
            values, run_ids = bucketed.setdefault(
                _bucket_label(group_by, created), ([], set())
            )
            values.append(value)
            run_ids.add(run_id)
        gaps = 0
        for label, start in time_buckets:
            values, run_ids = bucketed.get(label, ([], set()))
            bucket_value = _reduce(metric, resolved_stat, values) if values else None
            if bucket_value is None:
                gaps += 1
            series.append(
                {
                    "bucket": label,
                    "value": bucket_value,
                    "n": len(run_ids),
                    "bucket_start": _iso(start),
                }
            )
        if gaps:
            warnings.append(f"{gaps} gap bucket(s) in window (no matching capsules)")
    if not candidates:
        warnings.append("no capsules matched the window")

    unit: dict[str, Any]
    if metric == "cost":
        unit = {"kind": "currency", "currency": REPORT_CURRENCY}
    elif metric == "latency":
        unit = {"kind": "duration_ms", "stat": resolved_stat}
    else:
        unit = {"kind": "score", "name": metric.split(":", 1)[1]}

    report: dict[str, Any] = {
        "schema_version": TREND_SCHEMA_VERSION,
        "generated_at": _iso(now),
        "generator": _generator(),
        "metric": metric,
        "group_by": group_by,
        "window": {"since": since_iso, "until": until_iso},
        "unit": unit,
        "capsule_count": len(contributing),
        "skipped_count": skipped,
        "series": series,
    }
    if resolved_stat is not None:
        report["stat"] = resolved_stat
    if view_id is not None:
        report["view"] = view_id
    if predicates:
        report["filters"] = {"where": [pred.normalized() for pred in predicates]}
    if warnings:
        report["warnings"] = warnings
    return report
