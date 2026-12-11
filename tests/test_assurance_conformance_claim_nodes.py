"""A conformance map binds goal/strategy nodes only (ADR-0166 D3).

The ADR and ``docs/assurance-cases.md`` say a conformance map binds ``goal`` /
``strategy`` nodes to standard clauses, but ``conformance_receipt`` turned an
entry for *any* existing node into an ``observation``: a ``solution`` (evidence)
or ``context`` node was recorded as "argues toward clause X", a claim the
argument never makes. Such an entry is now a ``gap`` (``not_a_claim_node``).
"""

from __future__ import annotations

import pytest

from novafabric.assure.case import AssuranceCase, AssuranceNode
from novafabric.assure.conformance import (
    ConformanceMap,
    ConformanceMapEntry,
    Standard,
    conformance_receipt,
)

DIGEST = "c" * 64


def _case() -> AssuranceCase:
    return AssuranceCase(
        case_id="case-1",
        nodes=[
            AssuranceNode(id="G1", type="goal", statement="g", supported_by=["S1", "C1"]),
            AssuranceNode(id="S1", type="strategy", statement="s", supported_by=["Sn1", "A1"]),
            AssuranceNode(id="Sn1", type="solution", statement="evidence"),
            AssuranceNode(id="C1", type="context", statement="context"),
            AssuranceNode(id="A1", type="assumption", statement="assumption"),
        ],
    )


def _entry(node_id: str, clause: str = "8.1") -> ConformanceMapEntry:
    return ConformanceMapEntry(
        node_id=node_id, standard=Standard.ul_4600, clause_id=clause, claim_digest=DIGEST
    )


@pytest.mark.parametrize("node_id", ["G1", "S1"])
def test_goal_and_strategy_nodes_become_observations(node_id: str) -> None:
    receipt = conformance_receipt(_case(), ConformanceMap(entries=[_entry(node_id)]))
    assert [o["node_id"] for o in receipt["observations"]] == [node_id]
    assert receipt["gaps"] == []


@pytest.mark.parametrize(
    ("node_id", "node_type"),
    [
        ("Sn1", "solution"),
        ("C1", "context"),
        ("A1", "assumption"),
    ],
)
def test_other_node_types_become_gaps_not_observations(node_id: str, node_type: str) -> None:
    receipt = conformance_receipt(_case(), ConformanceMap(entries=[_entry(node_id)]))
    assert receipt["observations"] == []
    assert receipt["gaps"] == [
        {"node_id": node_id, "issue": "not_a_claim_node", "node_type": node_type}
    ]


def test_mixed_map_keeps_order_and_unknown_node_gaps() -> None:
    cmap = ConformanceMap(entries=[_entry("G1"), _entry("Sn1"), _entry("GHOST"), _entry("S1")])
    receipt = conformance_receipt(_case(), cmap)
    assert [o["node_id"] for o in receipt["observations"]] == ["G1", "S1"]
    assert [(g["node_id"], g["issue"]) for g in receipt["gaps"]] == [
        ("Sn1", "not_a_claim_node"),
        ("GHOST", "unknown_node"),
    ]


def test_receipt_is_deterministic() -> None:
    cmap = ConformanceMap(entries=[_entry("Sn1"), _entry("G1")])
    assert conformance_receipt(_case(), cmap) == conformance_receipt(_case(), cmap)
