"""A cyclic argument names the cycle, even with nodes hanging below it.

``_find_cycle`` walked ``supported_by`` edges *down* from the smallest node
Kahn's algorithm rejected. A node supported only by a node on the cycle is
rejected too, without being on any cycle, and the downward walk dead-ended on
it: ``CyclicArgumentError`` then reported "A1" or "B -> BA" as the cycle,
naming nodes that are not on one. These tests pin that the reported path is a
real cycle of the graph.
"""

from __future__ import annotations

import pytest

from novafabric.assure.case import (
    AssuranceCase,
    AssuranceNode,
    CyclicArgumentError,
    build_case,
    validate_case,
    verify_case,
)


def _node(nid: str, kind: str, *children: str) -> AssuranceNode:
    return AssuranceNode(id=nid, type=kind, statement=nid, supported_by=list(children))


def _is_cycle_of(case: AssuranceCase, cycle: list[str]) -> bool:
    edges = {n.id: set(n.supported_by) for n in case.nodes}
    return (
        len(cycle) >= 2
        and cycle[0] == cycle[-1]
        and all(cycle[i + 1] in edges[cycle[i]] for i in range(len(cycle) - 1))
    )


def test_a_leaf_below_the_cycle_with_the_smallest_id_is_not_reported() -> None:
    """``A1`` sorts first among the rejected nodes but is on no cycle."""
    case = AssuranceCase(
        case_id="c",
        nodes=[
            _node("G1", "goal", "X"),
            _node("X", "strategy", "Y"),
            _node("Y", "strategy", "X", "A1"),
            _node("A1", "solution"),
        ],
    )
    with pytest.raises(CyclicArgumentError) as excinfo:
        build_case(case)
    assert excinfo.value.cycle == ["X", "Y", "X"]
    assert _is_cycle_of(case, excinfo.value.cycle)
    assert "A1" not in str(excinfo.value)


def test_a_smaller_child_off_the_cycle_is_not_followed() -> None:
    """From ``B`` the smallest child is ``BA``, a dead end; the cycle is B -> C -> B."""
    case = AssuranceCase(
        case_id="c",
        nodes=[
            _node("G1", "goal", "B"),
            _node("B", "strategy", "BA", "C"),
            _node("C", "strategy", "B"),
            _node("BA", "solution"),
        ],
    )
    with pytest.raises(CyclicArgumentError) as excinfo:
        build_case(case)
    assert excinfo.value.cycle == ["B", "C", "B"]
    assert _is_cycle_of(case, excinfo.value.cycle)


def test_validate_case_reports_the_real_cycle() -> None:
    case = AssuranceCase(
        case_id="c",
        nodes=[
            _node("G1", "goal", "X"),
            _node("X", "strategy", "Y"),
            _node("Y", "strategy", "X", "A1"),
            _node("A1", "solution"),
        ],
    )
    result = validate_case(case)
    assert result.valid is False
    assert any("X -> Y -> X" in e for e in result.errors)
    assert not any("cycle detected in the supported_by graph: A1" in e for e in result.errors)
    assert verify_case(case).acyclic is False


def test_the_cycle_is_reported_from_its_smallest_id_in_supported_by_order() -> None:
    case = AssuranceCase(
        case_id="c",
        nodes=[
            _node("G1", "goal", "M"),
            _node("M", "strategy", "Z"),
            _node("Z", "strategy", "D"),
            _node("D", "strategy", "M"),
        ],
    )
    with pytest.raises(CyclicArgumentError) as excinfo:
        build_case(case)
    assert excinfo.value.cycle == ["D", "M", "Z", "D"]
    assert _is_cycle_of(case, excinfo.value.cycle)


def test_two_cycles_report_one_of_them_deterministically() -> None:
    nodes = [
        _node("G1", "goal", "P", "R"),
        _node("P", "strategy", "Q"),
        _node("Q", "strategy", "P"),
        _node("R", "strategy", "S"),
        _node("S", "strategy", "R"),
    ]
    case = AssuranceCase(case_id="c", nodes=nodes)
    reversed_case = AssuranceCase(case_id="c", nodes=list(reversed(nodes)))
    with pytest.raises(CyclicArgumentError) as first:
        build_case(case)
    with pytest.raises(CyclicArgumentError) as second:
        build_case(reversed_case)
    assert first.value.cycle == second.value.cycle == ["P", "Q", "P"]
