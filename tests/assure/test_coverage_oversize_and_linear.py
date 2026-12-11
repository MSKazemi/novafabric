"""Coverage reports every unresolved leaf, and walks the graph once (ADR-0166 D4).

Two defects in ``compute_argument_coverage``:

* ``unsupported_leaves`` came from ``validate_case``, which returns early with no leaves on a
  case over ``MAX_CASE_NODES``. Such a case reported "0 unsupported leaves" for leaves that were
  never checked.
* ``goals_with_resolvable_leaf`` walked the graph once per goal, so a long goal chain made the
  read quadratic. It is now one walk over the reversed edges.
"""
from __future__ import annotations

import pytest

import novafabric.assure.case as case_mod
from novafabric.assure.case import AssuranceCase, AssuranceNode, EvidenceRef, NodeType
from novafabric.assure.coverage import compute_argument_coverage


def _goal(nid: str, children: list[str]) -> AssuranceNode:
    return AssuranceNode(id=nid, type=NodeType.goal, statement="g", supported_by=children)


def _solution(nid: str, digest: str) -> AssuranceNode:
    return AssuranceNode(
        id=nid,
        type=NodeType.solution,
        statement="s",
        evidence_refs=[EvidenceRef(ref="capsule://x", digest=digest)],
    )


def test_an_oversized_case_still_lists_every_unsupported_leaf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Lower the cap instead of building 100,001 nodes: validate_case reads it at call time.
    monkeypatch.setattr(case_mod, "MAX_CASE_NODES", 3)
    case = AssuranceCase(
        case_id="big",
        nodes=[_solution(f"S{i}", f"d{i}") for i in range(4)],
    )
    assert case_mod.validate_case(case).unsupported_leaves == []  # the early return

    cov = compute_argument_coverage(case, resolvable_digests=set())

    assert cov.unsupported_leaves == ["S0", "S1", "S2", "S3"]


def test_an_oversized_case_with_resolving_leaves_lists_only_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(case_mod, "MAX_CASE_NODES", 2)
    case = AssuranceCase(
        case_id="big",
        nodes=[_goal("G", ["S0", "S1"]), _solution("S0", "d0"), _solution("S1", "d1")],
    )

    cov = compute_argument_coverage(case, resolvable_digests={"sha256:d0"})

    assert cov.unsupported_leaves == ["S1"]
    assert cov.goals_with_resolvable_leaf == 1


def test_a_long_goal_chain_is_counted_correctly() -> None:
    # Quadratic before: each of the 20,000 goals walked the rest of the chain.
    n = 20_000
    nodes = [_goal(f"G{i}", [f"G{i + 1}"]) for i in range(n - 1)]
    nodes.append(_goal(f"G{n - 1}", ["S"]))
    nodes.append(_solution("S", "d1"))
    case = AssuranceCase(case_id="chain", nodes=nodes)

    cov = compute_argument_coverage(case, resolvable_digests={"d1"})

    assert cov.total_goals == n
    assert cov.goals_with_resolvable_leaf == n
    assert cov.unsupported_leaves == []


def test_only_goals_above_a_resolving_leaf_are_counted() -> None:
    case = AssuranceCase(
        case_id="c",
        nodes=[
            _goal("G", ["G_ok", "G_bad"]),
            _goal("G_ok", ["S_ok"]),
            _goal("G_bad", ["S_bad"]),
            _solution("S_ok", "d_ok"),
            _solution("S_bad", "d_bad"),
        ],
    )

    cov = compute_argument_coverage(case, resolvable_digests={"d_ok"})

    assert cov.total_goals == 3
    assert cov.goals_with_resolvable_leaf == 2  # G and G_ok, not G_bad
    assert cov.unsupported_leaves == ["S_bad"]


def test_a_cycle_and_a_dangling_reference_do_not_break_the_walk() -> None:
    # Coverage reads malformed graphs too; structure errors are assure-case's to report.
    case = AssuranceCase(
        case_id="c",
        nodes=[
            _goal("A", ["B", "missing"]),
            _goal("B", ["A", "S"]),
            _goal("C", ["missing"]),
            _solution("S", "d1"),
        ],
    )

    cov = compute_argument_coverage(case, resolvable_digests={"d1"})

    assert cov.total_goals == 3
    assert cov.goals_with_resolvable_leaf == 2  # A and B reach S; C does not
    assert cov.unsupported_leaves == []


def test_no_resolvable_digest_counts_no_goal() -> None:
    case = AssuranceCase(case_id="c", nodes=[_goal("G", ["S"]), _solution("S", "d1")])

    cov = compute_argument_coverage(case)

    assert cov.goals_with_resolvable_leaf == 0
    assert cov.unsupported_leaves == ["S"]
