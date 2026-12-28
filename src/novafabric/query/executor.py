"""Query execution — filter, group, aggregate, and canonical JSON (ADR-0129 P3).

The engine filters (parameterized SQL over the derived in-memory index); the
aggregation itself runs here in pure Python so both backends (DuckDB and
stdlib SQLite) produce byte-identical results — including percentiles, which
use linear interpolation on the sorted values.

Aggregation semantics (deterministic, spec-aligned):

- ``count()`` — number of **distinct capsules** (run ids) matched.
- ``sum/avg/min/max/pXX(metric)`` — over the non-null metric values of the
  matched model-call rows (standard SQL null semantics: a capsule without
  the metric is excluded from that aggregate but still counted).
- ``FUNC(score[name])`` — over matched score rows with that name.
- Groups are the union of group keys seen in call rows and score rows; an
  aggregate with no contributing values renders as ``null``.
- Group cardinality is capped (:data:`~novafabric.query.model.MAX_GROUPS`);
  exceeding it refuses the query with guidance, never an unbounded scan.
"""

from __future__ import annotations

import math
from array import array
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final

from novafabric.eval.scores import score_caveats
from novafabric.query.cache import CapsuleScan, Progress, ScanLimits
from novafabric.query.engine import QueryIndex
from novafabric.query.errors import QueryExecutionError
from novafabric.query.indexer import CallRow, ScoreRow, unusable_field
from novafabric.query.model import (
    MAX_GROUPS,
    MAX_SCOPE_EXPANSION,
    QUERY_SCHEMA_VERSION,
    Aggregate,
    Predicate,
    QueryPlan,
    Scope,
)
from novafabric.query.parser import parse_duration, parse_timestamp, since_from

_EPOCH_ISO = "1970-01-01T00:00:00Z"


def _iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def resolve_time_window(
    since: str | None, until: str | None, now: datetime
) -> tuple[float | None, float, str, str]:
    """Resolve the raw since/until clause values against *now*.

    Returns ``(since_epoch, until_epoch, since_iso, until_iso)``; an absent
    ``since`` means an unbounded start (rendered as the Unix epoch).
    """
    until_dt = parse_timestamp(until, clause="until") if until is not None else now
    since_epoch: float | None = None
    since_iso = _EPOCH_ISO
    if since is not None:
        duration = parse_duration(since)
        since_dt = since_from(now, duration, since) if duration is not None else parse_timestamp(
            since, clause="since"
        )
        since_epoch = since_dt.timestamp()
        since_iso = _iso(since_dt)
    return since_epoch, until_dt.timestamp(), since_iso, _iso(until_dt)


def _percentile(values: Iterable[float], p: int) -> float:
    """Linear-interpolation percentile over sorted values (numpy 'linear')."""
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (p / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


_TOKEN_METRICS: Final = frozenset({"prompt_tokens", "completion_tokens", "total_tokens"})


def _is_call(row: dict[str, Any]) -> bool:
    """Whether *row* is a model call, not the row for a capsule without any.

    That row holds nothing. A call may name no model and still has its duration.
    """
    return any(
        row.get(column) is not None for column in ("model", "latency", "cost", *_TOKEN_METRICS)
    )


def _aggregate_values(func: str, values: Sequence[float]) -> float | None:
    if not values:
        return None
    if func == "sum":
        return sum(values)
    if func == "avg":
        return sum(values) / len(values)
    if func == "min":
        return min(values)
    if func == "max":
        return max(values)
    return _percentile(values, int(func[1:]))  # pXX — validated at parse time


def _derived_value(agg: Aggregate, row: dict[str, Any]) -> float | None:
    """Evaluate a derived aggregate over an already-computed row (ADR-0236 D4).

    **A ratio with a zero or absent denominator is undefined, and undefined is
    not zero.** "0 errors out of 0 runs" is not a 0% error rate — it is no
    information, and rendering it as 0% invents a reassuring data point that
    never existed. ``None`` is what the rest of this executor already uses for
    "no value" (:func:`_aggregate_values` returns it for an empty group), so a
    consumer that already handles a missing average handles this too, and
    ADR-0234 D2's rule governs how it is displayed.

    The same applies to an absent *numerator*: a group with no cost rows has no
    cost, not zero cost, and dividing an absent thing yields an absent thing.
    """
    numerator = row.get(agg.numerator or "")
    denominator = row.get(agg.denominator or "")
    if numerator is None or denominator is None:
        return None
    try:
        denominator = float(denominator)
    except (TypeError, ValueError):
        return None
    if denominator == 0:
        return None
    try:
        return float(numerator) / denominator
    except (TypeError, ValueError):
        return None


class _Groups:
    """Bounded accumulator of group-key → per-aggregate value lists."""

    def __init__(self, plan: QueryPlan, *, note_scores: bool = False) -> None:
        self._plan = plan
        #: The single scores behind the figures, kept for :meth:`score_notes`.
        self._marks: list[tuple[str, tuple[str, str], float, bool]] | None = (
            [] if note_scores else None
        )
        self._data: dict[tuple[Any, ...], dict[str, array[float]]] = {}
        #: One string per run id, however many rows and groups name it.
        self._ids: dict[str, str] = {}
        self._run_ids: dict[tuple[Any, ...], set[str]] = {}
        self._currencies: dict[tuple[Any, ...], set[str]] = {}
        #: Cost figures left null by :meth:`rows` because they mix currencies.
        self.mixed_currency: list[dict[str, Any]] = []
        #: Per group and token metric, the model calls that did not report it.
        self._unreported: dict[tuple[Any, ...], dict[str, int]] = {}
        #: Token sums of :meth:`rows` that leave such calls out.
        self.partial_tokens: list[dict[str, Any]] = []

    def _key(self, row: dict[str, Any]) -> tuple[Any, ...]:
        return tuple(row[dim] for dim in self._plan.group_by)

    def _bucket(self, key: tuple[Any, ...]) -> dict[str, array[float]]:
        if key not in self._data:
            if len(self._data) >= MAX_GROUPS:
                raise QueryExecutionError(
                    f"group_by would produce more than {MAX_GROUPS} groups; "
                    "narrow the group_by or add a where filter"
                )
            self._data[key] = {}
            self._run_ids[key] = set()
        return self._data[key]

    def add_call_row(self, row: dict[str, Any], call_aggs: list[Aggregate]) -> None:
        key = self._key(row)
        bucket = self._bucket(key)
        run_id = str(row["run_id"])
        self._run_ids[key].add(self._ids.setdefault(run_id, run_id))
        if row.get("cost") is not None:
            # A cost recorded without a currency is read as USD, as `nova cost` does.
            self._currencies.setdefault(key, set()).add(row.get("cost_currency") or "USD")
        for agg in call_aggs:
            value = row.get(agg.metric or "")
            if value is not None:
                bucket.setdefault(agg.alias, array("d")).append(float(value))
            elif agg.func == "sum" and agg.metric in _TOKEN_METRICS and _is_call(row):
                missing = self._unreported.setdefault(key, {})
                missing[agg.alias] = missing.get(agg.alias, 0) + 1

    def add_score_row(self, row: dict[str, Any], score_aggs: list[Aggregate]) -> None:
        matching = [agg for agg in score_aggs if agg.score_name == row["name"]]
        if not matching:
            return
        key = self._key(row)
        bucket = self._bucket(key)
        for agg in matching:
            bucket.setdefault(agg.alias, array("d")).append(float(row["value"]))
        if self._marks is not None:
            subject = (str(row["run_id"]), str(row["subject"]))
            self._marks.append(
                (row["name"], subject, row["value"], bool(row["imported_human"]))
            )

    def score_notes(self) -> list[str]:
        """What the score figures do not say (:func:`~novafabric.eval.scores.score_caveats`)."""
        return score_caveats(self._marks or ())

    def rows(self) -> list[dict[str, Any]]:
        plan = self._plan
        out: list[dict[str, Any]] = []
        for key in sorted(self._data, key=lambda k: tuple(str(v) for v in k)):
            row: dict[str, Any] = dict(zip(plan.group_by, key))
            bucket = self._data[key]
            for agg in plan.selects:
                if agg.is_derived:
                    continue  # second pass — operands must exist first
                if agg.func == "count":
                    row[agg.alias] = len(self._run_ids[key])
                else:
                    row[agg.alias] = _aggregate_values(agg.func, bucket.get(agg.alias, array("d")))
                unreported = self._unreported.get(key, {}).get(agg.alias)
                if unreported:
                    self.partial_tokens.append(
                        {
                            "alias": agg.alias,
                            "group": {dim: row[dim] for dim in plan.group_by},
                            "calls_without_tokens": unreported,
                        }
                    )
                currencies = self._currencies.get(key, set())
                if agg.metric == "cost" and len(currencies) > 1:
                    # No rate to convert with, so there is no figure (never a sum
                    # or a percentile across currencies).
                    row[agg.alias] = None
                    self.mixed_currency.append(
                        {
                            "alias": agg.alias,
                            "group": {dim: row[dim] for dim in plan.group_by},
                            "currencies": sorted(currencies),
                        }
                    )
            for agg in plan.selects:
                if agg.is_derived:
                    row[agg.alias] = _derived_value(agg, row)
            out.append(row)
        return out


def _order_rows(rows: list[dict[str, Any]], plan: QueryPlan) -> list[dict[str, Any]]:
    by = plan.order_by.by
    reverse = plan.order_by.direction == "desc"

    def sort_key(row: dict[str, Any]) -> tuple[int, Any]:
        value = row.get(by)
        if value is None:
            # None sorts after every real value regardless of direction.
            return (1, 0) if not reverse else (-1, 0)
        return (0, value)

    return sorted(rows, key=sort_key, reverse=reverse)


# ---------------------------------------------------------------------------
# ADR-0233 — filter scope over the capsule tree
# ---------------------------------------------------------------------------

#: Depth bound for the walk up the parent chain. `CapsuleTreeAssembler` enforces
#: its own depth limit when it assembles a tree, but the *index* is a flat row
#: set that can contain a malformed or partially-written chain, so the walk here
#: needs its own guard: an unbounded walk over a cycle hangs the query.
_MAX_PARENT_WALK: Final[int] = 64


@dataclass(frozen=True)
class ScopeExpansion:
    """The capsules a scope selects, and everything that was not certain about it."""

    run_ids: frozenset[str]
    truncated: bool
    #: ADR-0233 D4 — why the set may be missing capsules that exist. A `tree`
    #: result that looks complete while children are still in flight is a wrong
    #: answer presented confidently, so the reasons travel with the result.
    incomplete_reasons: tuple[str, ...]


#: ``(children_expected, children_arrived, orphan_reason)`` per capsule — the
#: three fields ADR-0233 D4 needs to decide whether a tree is complete.
_Completeness = tuple[int | None, int | None, str | None]


class _Tree:
    """What is kept of every scanned capsule: its parent, children and start time.

    Of the *whole* scan rather than of the matches, because `tree` scope must return
    capsules that do **not** match the filter — the siblings are the point of asking
    for the tree.
    """

    def __init__(self) -> None:
        self.parent_of: dict[str, str | None] = {}
        self.children_of: dict[str, set[str]] = {}
        self.completeness: dict[str, _Completeness] = {}
        self.created: dict[str, float] = {}

    def follow(
        self, scan: CapsuleScan
    ) -> Iterator[tuple[list[CallRow], list[ScoreRow]]]:
        """The capsules of *scan*, each noted here as it passes."""
        for calls, scores in scan:
            self._add(calls[0])  # a capsule has a row even without a model call
            yield calls, scores

    def _add(self, row: CallRow) -> None:
        self.parent_of.setdefault(row.run_id, row.parent_run_id)
        self.completeness.setdefault(
            row.run_id, (row.children_expected, row.children_arrived, row.orphan_reason)
        )
        if row.parent_run_id:
            self.children_of.setdefault(row.parent_run_id, set()).add(row.run_id)
        created = float(row.created_at)
        self.created[row.run_id] = max(self.created.get(row.run_id, 0.0), created)


def _root_of(run_id: str, parent_of: dict[str, str | None]) -> str:
    """Walk to the root. A cycle or a chain longer than the bound stops where it is.

    Stopping rather than raising is deliberate: a malformed chain is a property
    of one capsule's recorded metadata, and it should degrade that capsule's
    scope answer, not fail an otherwise valid query over thousands of others.
    """
    seen: set[str] = {run_id}
    current = run_id
    for _ in range(_MAX_PARENT_WALK):
        parent = parent_of.get(current)
        if not parent or parent in seen or parent not in parent_of:
            return current
        seen.add(parent)
        current = parent
    return current


def _expand_scope(scope: Scope, tree: _Tree, matched: set[str]) -> ScopeExpansion:
    """Widen a set of matching run ids to *scope* (ADR-0233 D1/D3/D4)."""
    if scope is Scope.NODE or not matched:
        return ScopeExpansion(frozenset(matched), truncated=False, incomplete_reasons=())

    parent_of, children_of = tree.parent_of, tree.children_of
    roots = {_root_of(run_id, parent_of) for run_id in matched}
    # A top capsule can still name a parent that has no capsule here: the parent
    # is still running, or was not collected. That tree is not complete, and the
    # other children of that parent belong to it.
    absent = {
        parent
        for parent in (parent_of.get(root) for root in roots)
        if parent and parent not in parent_of
    }

    if scope is Scope.ROOT:
        selected = set(roots)
    else:
        # Breadth-first from each root, bounded. Expanding per *matching row*
        # would be quadratic on a wide distributed run; expanding per distinct
        # root visits each capsule once.
        selected = set()
        queue = list(roots)
        for parent in sorted(absent):
            queue.extend(children_of[parent])
        while queue and len(selected) < MAX_SCOPE_EXPANSION:
            current = queue.pop()
            if current in selected:
                continue
            selected.add(current)
            queue.extend(children_of.get(current, set()) - selected)

    truncated = len(selected) >= MAX_SCOPE_EXPANSION
    if truncated:
        selected = set(sorted(selected)[:MAX_SCOPE_EXPANSION])

    reasons: list[str] = [
        f"{parent}: parent capsule is not in the capsule directory, so this tree "
        "may be missing capsules"
        for parent in sorted(absent)
    ]
    for run_id in sorted(selected):
        expected, arrived, orphan_reason = tree.completeness.get(run_id, (None, None, None))
        if orphan_reason:
            reasons.append(f"{run_id}: orphan placeholder ({orphan_reason})")
        elif expected is not None and arrived is not None and arrived < expected:
            reasons.append(
                f"{run_id}: {arrived} of {expected} children have arrived, so this "
                "tree is still filling"
            )
    return ScopeExpansion(
        run_ids=frozenset(selected),
        truncated=truncated,
        incomplete_reasons=tuple(reasons),
    )


def _with_unusable(expansion: ScopeExpansion, scope: Scope, skipped: int) -> ScopeExpansion:
    """A tree cannot be called complete when a capsule that may belong to it was skipped."""
    if scope is Scope.NODE or not skipped:
        return expansion
    return ScopeExpansion(
        run_ids=expansion.run_ids,
        truncated=expansion.truncated,
        incomplete_reasons=(
            *expansion.incomplete_reasons,
            f"{skipped} unusable capsule(s) were skipped and may belong to this tree",
        ),
    )


def run_query(
    plan: QueryPlan,
    capsule_dir: str | Path,
    *,
    engine: str | None = None,
    now: datetime | None = None,
    use_cache: bool = True,
    rebuild_cache: bool = False,
    limits: ScanLimits | None = None,
    progress: Progress | None = None,
    note_scores: bool = False,
) -> dict[str, Any]:
    """Execute a parsed query over a local capsule directory, offline.

    The **capsules** are read-only: they are signed evidence and nothing here
    writes to them. Since ADR-0225 the parsed rows are cached under
    ``NOVAFABRIC_HOME`` so an unchanged capsule is not re-parsed on every query,
    which is where ~92% of the scan time went. Pass ``use_cache=False`` for the
    authoritative full scan, or ``rebuild_cache=True`` to discard and rewrite
    the stored rows. A cache that is missing, stale or damaged costs time, never
    correctness (ADR-0225 D3).

    No server, no network.

    A capsule that cannot be indexed is left out of every figure and named in
    the optional ``unusable_capsules`` field (``total`` and ``capsule_ids``).

    With *limits* (a server) a query over more than one request may read is refused
    with :class:`QueryExecutionError`, or :class:`QueryNotReadyError` while the row
    cache is still being filled: never a figure over some of the runs. *progress* is
    called with ``(done, total)`` runs while new ones are added to the row cache.

    With *note_scores*, the optional ``score_caveats`` field says what the score
    figures hide: differing scores of one subject, and imported human scores.
    """
    now = now or datetime.now(timezone.utc)
    since_epoch, until_epoch, since_iso, until_iso = resolve_time_window(
        plan.since, plan.until, now
    )
    scan = CapsuleScan(
        capsule_dir,
        use_cache=use_cache,
        rebuild=rebuild_cache,
        limits=limits,
        progress=progress,
        # A tree can hold capsules from before the window.
        since_epoch=since_epoch if plan.scope is Scope.NODE else None,
    )
    tree = _Tree()
    groups = _Groups(plan, note_scores=note_scores)
    call_aggs = [agg for agg in plan.selects if agg.metric and agg.metric != "score"]
    score_aggs = [agg for agg in plan.selects if agg.metric == "score"]
    index = QueryIndex.create(engine=engine)
    expansion = ScopeExpansion(frozenset(), truncated=False, incomplete_reasons=())
    window = (since_epoch, until_epoch)
    try:
        index.load(tree.follow(scan), *window)
        if plan.scope is Scope.NODE:
            for row in index.each_call(plan.where, *window):
                groups.add_call_row(row, call_aggs)
            if score_aggs:
                for row in index.each_score(plan.where, *window, for_aggregation=True):
                    groups.add_score_row(row, score_aggs)
        else:
            # ADR-0233: widen the matched capsules to the plan's scope, then
            # re-fetch **without** the predicates — `tree` scope must return the
            # siblings that did *not* match, which is the whole point of asking for
            # the tree.
            matched_ids = {str(r["run_id"]) for r in index.each_call(plan.where, *window)}
            if score_aggs:
                matched_ids |= {
                    str(r["run_id"])
                    for r in index.each_score(plan.where, *window, for_aggregation=True)
                }
            expansion = _expand_scope(plan.scope, tree, matched_ids)
            present: set[str] = set()
            for row in index.each_call((), *window):
                if row["run_id"] in expansion.run_ids:
                    present.add(row["run_id"])
                    groups.add_call_row(row, call_aggs)
            if score_aggs:
                for row in index.each_score((), *window):
                    if row["run_id"] in expansion.run_ids:
                        present.add(row["run_id"])
                        groups.add_score_row(row, score_aggs)

            # A capsule can be in the tree and outside the query's time window.
            # Reporting it is D4's whole point: a tree that renders as complete
            # while some of it was filtered out by `--since` is a wrong answer
            # presented confidently.
            outside = sorted(expansion.run_ids - present)
            if outside:
                expansion = ScopeExpansion(
                    run_ids=expansion.run_ids,
                    truncated=expansion.truncated,
                    incomplete_reasons=(
                        *expansion.incomplete_reasons,
                        f"{len(outside)} capsule(s) in the tree fall outside the "
                        "query's time window and are not represented in these rows",
                    ),
                )
    finally:
        index.close()

    expansion = _with_unusable(expansion, plan.scope, len(scan.unusable))

    result_rows = _order_rows(groups.rows(), plan)
    truncated = len(result_rows) > plan.limit or expansion.truncated
    result_rows = result_rows[: plan.limit]
    caveats = groups.score_notes()

    # Emitted only when a scope was actually asked for. Under the default
    # `node` the result is byte-identical to the pre-ADR-0233 shape, which is
    # what keeps this additive for every existing consumer and for the spec's
    # exact-key contract. The distinction is meaningful either way: an **absent**
    # block means no expansion was requested, while a present one with an empty
    # `incomplete_reasons` means the tree was checked and found complete.
    scope_block: dict[str, Any] | None = None
    if plan.scope is not Scope.NODE:
        scope_block = {
            "scope": plan.scope.value,
            "capsules_selected": len(expansion.run_ids),
            "expansion_truncated": expansion.truncated,
            "incomplete_reasons": list(expansion.incomplete_reasons),
            "complete": not expansion.incomplete_reasons and not expansion.truncated,
        }

    return {
        "schema_version": QUERY_SCHEMA_VERSION,
        "generated_at": _iso(now),
        "query": plan.to_query_object(),
        "time_window": {"since": since_iso, "until": until_iso},
        "columns": list(plan.group_by) + [agg.alias for agg in plan.selects],
        "rows": result_rows,
        "row_count": len(result_rows),
        "truncated": truncated,
        **({"tree_scope": scope_block} if scope_block is not None else {}),
        **unusable_field([u.capsule_id for u in scan.unusable]),
        # Additive: present only when asked for and there is something to say.
        **({"score_caveats": caveats} if caveats else {}),
        # Additive: present only when a cost figure was left null for this reason.
        **(
            {"mixed_currency_aggregates": groups.mixed_currency}
            if groups.mixed_currency
            else {}
        ),
        # Additive: present only when a token sum leaves out calls that reported none.
        **(
            {"partial_token_aggregates": groups.partial_tokens}
            if groups.partial_tokens
            else {}
        ),
        "index": {
            "engine": index.info.engine,
            "built_at": index.info.built_at,
            "capsule_count": index.info.capsule_count,
        },
    }


@dataclass(frozen=True)
class RunSelection:
    """The run ids a filter selects — the run-list analogue of :func:`run_query`.

    ADR-0232 D1 + ADR-0233: the dashboard's filter bar narrows a *list of runs*,
    not an aggregate, so it needs the matching capsules themselves. This is the
    same index, the same predicates and the same scope expansion ``run_query``
    uses — only the projection differs — so the bar cannot select a run that
    ``nova query --where`` with the same predicates would not have counted.
    """

    #: Newest first, at most ``limit`` long.
    run_ids: tuple[str, ...]
    #: How many capsules the filter + scope selected before ``limit`` applied.
    matched: int
    #: ``matched > limit`` **or** the scope expansion hit its bound. Either way
    #: the list is not the whole answer, and ADR-0234 D2 forbids implying it is.
    truncated: bool
    scope: Scope
    incomplete_reasons: tuple[str, ...]
    since_iso: str
    until_iso: str
    #: Ids of the capsules the scan could not index, so never selected.
    unusable: tuple[str, ...] = ()


def select_run_ids(
    predicates: tuple[Predicate, ...],
    capsule_dir: str | Path,
    *,
    scope: Scope = Scope.NODE,
    since: str | None = None,
    until: str | None = None,
    limit: int = 100,
    engine: str | None = None,
    now: datetime | None = None,
    use_cache: bool = True,
    limits: ScanLimits | None = None,
) -> RunSelection:
    """Run ids matching *predicates* inside the time window, widened to *scope*.

    Read-only, offline and bounded: ``limit`` caps the returned ids and the
    scope expansion is capped by ``MAX_SCOPE_EXPANSION`` exactly as in
    :func:`run_query`. Ordering is newest ``created_at`` first. With *limits* (a
    server) runs can be left out: the selection is then ``truncated`` and
    ``incomplete_reasons`` says why.
    """
    if limit < 1:
        raise QueryExecutionError("limit must be at least 1")
    now = now or datetime.now(timezone.utc)
    since_epoch, until_epoch, since_iso, until_iso = resolve_time_window(since, until, now)
    scan = CapsuleScan(
        capsule_dir,
        use_cache=use_cache,
        limits=limits,
        since_epoch=since_epoch if scope is Scope.NODE else None,
        newest_first=True,
    )
    tree = _Tree()
    index = QueryIndex.create(engine=engine)
    try:
        index.load(tree.follow(scan), since_epoch, until_epoch)
        matched_ids = {
            str(r["run_id"]) for r in index.each_call(predicates, since_epoch, until_epoch)
        }
        matched_ids |= {
            str(r["run_id"]) for r in index.each_score(predicates, since_epoch, until_epoch)
        }
    finally:
        index.close()

    expansion = _with_unusable(
        _expand_scope(scope, tree, matched_ids), scope, len(scan.unusable)
    )

    created = tree.created
    ordered = sorted(expansion.run_ids, key=lambda rid: (-created.get(rid, 0.0), rid))
    return RunSelection(
        run_ids=tuple(ordered[:limit]),
        matched=len(ordered),
        truncated=len(ordered) > limit or expansion.truncated or bool(scan.left_out),
        scope=scope,
        incomplete_reasons=(*scan.left_out, *expansion.incomplete_reasons),
        since_iso=since_iso,
        until_iso=until_iso,
        unusable=tuple(u.capsule_id for u in scan.unusable),
    )
