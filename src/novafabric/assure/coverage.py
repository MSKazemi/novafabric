"""Structural argument coverage for an assurance case (ADR-0166 D4, NF-348) — never a grade.

Confidence has a *negative view*: an argument is as strong as its weakest unanswered leaf and its
open challenges. ``compute_argument_coverage`` reports the **structural** coverage of the in-tree D1
argument graph, cross-cut by the D4 defeaters and the D2 currency ledger:

* ``total_goals`` — how many ``goal`` nodes the argument makes,
* ``goals_with_resolvable_leaf`` — how many of them transitively reach at least one ``solution``
  leaf whose evidence resolves offline,
* ``unsupported_leaves`` — the ``solution`` nodes with no resolvable evidence,
* ``open_defeaters`` — how many challenges are still unanswered,
* ``overdue_nodes`` — the nodes whose evidence window has expired at a *supplied* sealed time.

Per the ADR it reports coverage **and never a pass/fail grade or a numeric "assurance score"** that
could be read as a verdict: there is deliberately no grade/score/pass field. It is a pure read over
already-modelled facts — no capsule mutation, no capture-path change, and (honouring D2) currency is
only ever computed against an explicit ``as_of`` sealed time, never the system clock.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from novafabric.assure.case import (
    AssuranceCase,
    NodeType,
    _normalise_digest,
    _unsupported_leaves,
)
from novafabric.assure.currency import CurrencyLedger, IntervalStatus, compute_interval_status
from novafabric.assure.defeater import Defeater, open_defeaters


class ArgumentCoverage(BaseModel):
    """Structural coverage of an assurance-case argument — counts and gaps, never a grade.

    Intentionally carries **no** grade / score / pass / verdict field: it reports what is covered
    and what is open, and a qualified human draws the sufficiency conclusion.
    """

    total_goals: int
    goals_with_resolvable_leaf: int
    unsupported_leaves: list[str]
    open_defeaters: int
    overdue_nodes: list[str]


def _nodes_reaching(targets: set[str], edges: dict[str, list[str]]) -> set[str]:
    """Return every node with a ``supported_by`` path to one of *targets* (targets included).

    One iterative walk over the *reversed* edges, so the work is linear in nodes + edges.
    Walking forward from each goal in turn is quadratic: a long goal chain in a document this
    command reads from disk would make an offline read effectively hang.
    """
    parents: dict[str, list[str]] = {}
    for parent, children in edges.items():
        for child in children:
            parents.setdefault(child, []).append(parent)
    seen: set[str] = set()
    stack = list(targets)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(parents.get(n, []))
    return seen


def compute_argument_coverage(
    case: AssuranceCase,
    *,
    resolvable_digests: frozenset[str] | set[str] = frozenset(),
    defeaters: list[Defeater] | tuple[Defeater, ...] = (),
    ledger: CurrencyLedger | None = None,
    as_of: datetime | None = None,
) -> ArgumentCoverage:
    """Compute structural coverage of ``case`` — counts and gaps, never a grade.

    ``resolvable_digests`` are the capsule-root digests known to resolve offline (a ``solution``
    leaf counts as supported only if one of its evidence refs is in that set). ``defeaters``
    supplies the D4 challenges; only ``open`` ones are counted. ``ledger`` supplies the D2 currency
    entries; when it carries entries an explicit ``as_of`` sealed time is **required** — currency is
    never computed against the system clock (ADR-0166 D2).
    """
    # Normalised like validate_case's own set, so the two counts in one report cannot
    # disagree on sha256:-prefixed versus bare digests (review misc-3-10).
    resolvable = {_normalise_digest(d) for d in resolvable_digests}
    by_id = {n.id: n for n in case.nodes}
    edges = {n.id: list(n.supported_by) for n in case.nodes}

    # A solution leaf is "resolvable" when at least one of its evidence refs resolves offline.
    resolvable_solutions = {
        n.id
        for n in case.nodes
        if n.type is NodeType.solution
        and any(_normalise_digest(ref.digest) in resolvable for ref in n.evidence_refs)
    }

    goal_ids = [n.id for n in case.nodes if n.type is NodeType.goal]
    reaching = _nodes_reaching(resolvable_solutions, edges)
    goals_with_leaf = sum(1 for gid in goal_ids if gid in reaching)

    # Unsupported leaves — the D1 validator's own definition, so the two never drift apart.
    # Called directly, not through validate_case: that returns early (with no leaves) on a
    # case over MAX_CASE_NODES, which would report "0 unsupported" for leaves never checked.
    unsupported = _unsupported_leaves(case, resolvable)

    overdue: list[str] = []
    if ledger is not None and ledger.nodes:
        if as_of is None:
            raise ValueError(
                "as_of (a sealed time) is required to compute currency — never the system clock"
            )
        overdue = sorted(
            n.node_id
            for n in ledger.nodes
            if n.node_id in by_id
            and compute_interval_status(n, as_of=as_of) is IntervalStatus.overdue
        )

    return ArgumentCoverage(
        total_goals=len(goal_ids),
        goals_with_resolvable_leaf=goals_with_leaf,
        unsupported_leaves=unsupported,
        open_defeaters=len(open_defeaters(list(defeaters))),
        overdue_nodes=overdue,
    )
