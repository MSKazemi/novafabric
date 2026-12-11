"""The renewal delta sees a change to a clause id mapped under two standards (ADR-0166 D5).

Clause ids repeat across standards (ISO/IEC 42001 and 42005 both have a clause 4.1). The
delta keyed clauses by ``"<node_id>@<clause_id>"`` and kept only the last entry, so when one
node mapped the same id under two standards, a revision or removal of the other mapping
never reached ``clauses_revised``.
"""
from __future__ import annotations

from novafabric.assure.case import AssuranceCase, AssuranceNode, EvidenceRef, NodeType
from novafabric.assure.conformance import ConformanceMap, ConformanceMapEntry, Standard
from novafabric.assure.package import (
    RenewalDelta,
    build_assessor_package,
    compute_renewal_delta,
)


def _case() -> AssuranceCase:
    return AssuranceCase(
        case_id="C1",
        nodes=[
            AssuranceNode(id="G1", type=NodeType.goal, statement="safe", supported_by=["S1"]),
            AssuranceNode(
                id="S1",
                type=NodeType.solution,
                statement="evidence",
                evidence_refs=[EvidenceRef(ref="capsule://run-1", digest="a" * 64)],
            ),
        ],
    )


def _entry(standard: Standard, digest: str, clause: str = "4.1") -> ConformanceMapEntry:
    return ConformanceMapEntry(
        node_id="G1", standard=standard, clause_id=clause, claim_digest=digest
    )


def _delta(
    prior: list[ConformanceMapEntry], current: list[ConformanceMapEntry]
) -> RenewalDelta:
    return compute_renewal_delta(
        build_assessor_package(
            package_id="P1", case=_case(), conformance_map=ConformanceMap(entries=prior)
        ),
        build_assessor_package(
            package_id="P2", case=_case(), conformance_map=ConformanceMap(entries=current)
        ),
    )


def test_a_revision_under_the_first_of_two_standards_is_reported() -> None:
    # The 42001 entry comes first, so the old last-entry-wins map only ever saw 42005's.
    delta = _delta(
        [_entry(Standard.iso_iec_42001, "c" * 64), _entry(Standard.iso_iec_42005, "e" * 64)],
        [_entry(Standard.iso_iec_42001, "d" * 64), _entry(Standard.iso_iec_42005, "e" * 64)],
    )

    assert delta.clauses_revised == ["G1@4.1"]
    assert delta.clauses_added == []
    assert delta.clauses_removed == []


def test_dropping_one_of_two_standards_under_a_surviving_key_is_reported() -> None:
    delta = _delta(
        [_entry(Standard.iso_iec_42001, "c" * 64), _entry(Standard.iso_iec_42005, "e" * 64)],
        [_entry(Standard.iso_iec_42005, "e" * 64)],
    )

    assert delta.clauses_revised == ["G1@4.1"]
    assert delta.clauses_removed == []


def test_an_unchanged_two_standard_mapping_reports_nothing_in_any_order() -> None:
    delta = _delta(
        [_entry(Standard.iso_iec_42001, "c" * 64), _entry(Standard.iso_iec_42005, "e" * 64)],
        [_entry(Standard.iso_iec_42005, "e" * 64), _entry(Standard.iso_iec_42001, "c" * 64)],
    )

    assert delta.clauses_revised == []
    assert delta.clauses_added == []
    assert delta.clauses_removed == []


def test_a_single_standard_revision_keeps_the_documented_key_form() -> None:
    delta = _delta(
        [_entry(Standard.iso_iec_42001, "c" * 64, clause="8.3")],
        [_entry(Standard.iso_iec_42001, "d" * 64, clause="8.3")],
    )

    assert delta.clauses_revised == ["G1@8.3"]


def test_removing_the_whole_key_is_still_a_removal() -> None:
    delta = _delta(
        [_entry(Standard.iso_iec_42001, "c" * 64), _entry(Standard.iso_iec_42005, "e" * 64)],
        [],
    )

    assert delta.clauses_removed == ["G1@4.1"]
    assert delta.clauses_revised == []
