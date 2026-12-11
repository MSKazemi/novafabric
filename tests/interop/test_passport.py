"""Tests for the portable agent-passport projection (ADR-0149 / NF-179)."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from novafabric.interop.passport import (
    PASSPORT_COMPONENTS,
    ComponentState,
    PassportDocument,
    PassportStatus,
    build_passport,
)


def test_all_components_present_is_green() -> None:
    doc = build_passport(
        agent_ref="agent@v1",
        present={name: f"sha256:{name}" for name in PASSPORT_COMPONENTS},
    )
    assert doc.status is PassportStatus.green
    assert all(c.state is ComponentState.present for c in doc.components)
    # Every present component carries a ref (its digest), never a body.
    assert all(c.ref for c in doc.components)


def test_missing_identity_is_red() -> None:
    # identity is the anchor: without it there is no basis for a passport.
    present = {n: f"sha256:{n}" for n in PASSPORT_COMPONENTS if n != "identity"}
    doc = build_passport(agent_ref="agent@v1", present=present)
    assert doc.status is PassportStatus.red
    identity = next(c for c in doc.components if c.name == "identity")
    assert identity.state is ComponentState.absent


def test_missing_non_identity_component_is_amber() -> None:
    present = {n: f"sha256:{n}" for n in PASSPORT_COMPONENTS if n != "package"}
    doc = build_passport(agent_ref="agent@v1", present=present)
    assert doc.status is PassportStatus.amber
    package = next(c for c in doc.components if c.name == "package")
    assert package.state is ComponentState.absent


def test_opaque_ancestor_is_amber_not_green() -> None:
    # Honest amber: a component that exists but whose source cannot be attested
    # (e.g. an opaque lineage ancestor) must NOT be reported green.
    present = {n: f"sha256:{n}" for n in PASSPORT_COMPONENTS if n != "lineage"}
    doc = build_passport(agent_ref="agent@v1", present=present, opaque=("lineage",))
    assert doc.status is PassportStatus.amber
    lineage = next(c for c in doc.components if c.name == "lineage")
    assert lineage.state is ComponentState.opaque
    # An opaque component carries no fabricated ref.
    assert lineage.ref is None


def test_opaque_identity_is_amber_not_red() -> None:
    # identity present-but-opaque still anchors the passport (amber, not red).
    present = {n: f"sha256:{n}" for n in PASSPORT_COMPONENTS if n != "identity"}
    doc = build_passport(agent_ref="agent@v1", present=present, opaque=("identity",))
    assert doc.status is PassportStatus.amber


def test_projection_is_not_signed_first_slice() -> None:
    doc = build_passport(agent_ref="agent@v1", present={"identity": "sha256:x"})
    # This first slice is an unsigned projection; seal-path signing is a follow-on.
    assert doc.signed is False


def test_no_verdict_field_beyond_status() -> None:
    doc = build_passport(agent_ref="agent@v1", present={"identity": "sha256:x"})
    forbidden = {"valid", "trusted", "certified", "verdict", "compliant", "pass", "passed"}
    assert forbidden.isdisjoint(doc.model_dump().keys())


def test_unknown_component_rejected() -> None:
    with pytest.raises(ValueError):
        build_passport(agent_ref="agent@v1", present={"not_a_component": "sha256:x"})


def test_component_cannot_be_both_present_and_opaque() -> None:
    with pytest.raises(ValueError):
        build_passport(
            agent_ref="agent@v1",
            present={"identity": "sha256:x"},
            opaque=("identity",),
        )


# review misc-2-12: green is "present and resolvable (carried as a ref)"; an empty ref is
# neither, yet six empty strings gave green.


@pytest.mark.parametrize("empty", ["", "   ", "\n"])
def test_a_present_component_with_an_empty_ref_is_refused(empty: str) -> None:
    with pytest.raises(ValueError, match="empty ref"):
        build_passport(agent_ref="agent@v1", present={"identity": empty})


def test_six_empty_refs_cannot_make_a_green_passport() -> None:
    with pytest.raises(ValueError, match="empty ref"):
        build_passport(agent_ref="agent@v1", present=dict.fromkeys(PASSPORT_COMPONENTS, ""))


# A passport document read from a file is what `nova passport verify` re-derives the status
# from. An entry build_passport could not have produced used to be skipped or last-wins (or
# made build_passport raise a bare ValueError inside verify): it is now refused on load.


def _doc(components: list[dict[str, object]], status: str = "amber") -> dict[str, object]:
    return {"agent_ref": "agent@v1", "components": components, "status": status}


def test_every_document_build_passport_writes_loads_back_unchanged() -> None:
    for present, opaque in (
        ({n: f"sha256:{n}" for n in PASSPORT_COMPONENTS}, ()),
        ({"identity": "sha256:i"}, ("lineage",)),
        ({}, ()),
        ({"aibom": "sha256:a"}, ("identity",)),
    ):
        doc = build_passport(agent_ref="agent@v1", present=present, opaque=opaque)
        assert PassportDocument.model_validate(doc.model_dump(mode="json")) == doc


@pytest.mark.parametrize(
    ("components", "match"),
    [
        ([{"name": "not_a_component", "state": "present", "ref": "x"}], "unknown"),
        (
            [
                {"name": "identity", "state": "present", "ref": "sha256:i"},
                {"name": "identity", "state": "absent"},
            ],
            "more than once",
        ),
        (
            [
                {"name": "identity", "state": "present", "ref": "sha256:i"},
                {"name": "identity", "state": "opaque"},
            ],
            "more than once",
        ),
        ([{"name": "identity", "state": "present"}], "without a ref"),
        ([{"name": "identity", "state": "present", "ref": "  "}], "without a ref"),
        ([{"name": "identity", "state": "absent", "ref": "sha256:i"}], "carries a ref"),
        ([{"name": "lineage", "state": "opaque", "ref": "sha256:l"}], "carries a ref"),
    ],
)
def test_a_component_list_build_passport_could_not_write_is_refused(
    components: list[dict[str, object]], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        PassportDocument.model_validate(_doc(components))


def test_a_status_that_disagrees_with_the_components_still_loads() -> None:
    # verify must be able to read it to report the mismatch (exit 3).
    doc = PassportDocument.model_validate(
        _doc([{"name": "identity", "state": "present", "ref": "sha256:i"}], status="green")
    )
    assert doc.status is PassportStatus.green


def test_an_unlisted_component_reads_as_absent() -> None:
    doc = PassportDocument.model_validate(_doc([], status="red"))
    assert doc.components == []
