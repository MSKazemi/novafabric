"""Public-register crosswalks: a null or blank entry does not back a required field.

A key present with ``null`` or ``""`` used to be emitted as a backed field with no
value and left out of the manual-completion list, so the DRAFT read as complete.
"""
from __future__ import annotations

import pytest

from novafabric.compliance.export.public._supplied import supplied
from novafabric.compliance.export.public._transparency_register import (
    REGISTER_REQUIRED,
    RegisterStandard,
    build_transparency_register,
)
from novafabric.compliance.export.public.annex_viii import (
    ANNEX_VIII_REQUIRED,
    build_annex_viii_entry,
)

_ATRS = REGISTER_REQUIRED[RegisterStandard.atrs]


@pytest.mark.parametrize("blank", [None, "", "   ", "\n\t"])
def test_blank_declared_value_goes_to_manual_completion(blank) -> None:
    declared: dict[str, str | None] = dict.fromkeys(_ATRS, "declared")
    declared["tool_contact"] = blank
    record = build_transparency_register(
        standard="atrs", capsule_root="sha256:root", operator_declared=declared
    )
    assert record.manual_completion_required == ["tool_contact"]
    assert "tool_contact" not in {f.name for f in record.fields}
    assert len(record.fields) == len(_ATRS) - 1


def test_blank_capsule_ref_falls_through_to_declared_value() -> None:
    record = build_transparency_register(
        standard="helsinki",
        capsule_root="sha256:root",
        capsule_evidence={"purpose": ""},
        operator_declared={"purpose": "Route permit applications"},
    )
    purpose = next(f for f in record.fields if f.name == "purpose")
    assert purpose.source.value == "operator_declared"
    assert purpose.value == "Route permit applications"
    assert purpose.evidence_ref is None
    assert "purpose" not in record.manual_completion_required


def test_blank_everywhere_is_manual_for_transparency_register() -> None:
    record = build_transparency_register(
        standard="amsterdam",
        capsule_root="sha256:root",
        capsule_evidence={"legal_basis": None},
        operator_declared={"legal_basis": " "},
    )
    assert "legal_basis" in record.manual_completion_required


@pytest.mark.parametrize("blank", [None, "", "  "])
def test_annex_viii_blank_entry_is_unmapped(blank) -> None:
    declared: dict[str, str | None] = dict.fromkeys(ANNEX_VIII_REQUIRED, "declared")
    declared["provider_contact"] = blank
    entry = build_annex_viii_entry(
        capsule_root="sha256:root",
        operator_declared=declared,
        capsule_evidence={"conformity_assessment_ref": blank},
    )
    assert entry.unmapped_required == ["provider_contact"]
    conformity = next(f for f in entry.fields if f.name == "conformity_assessment_ref")
    # The blank capsule ref fell through to the declared value.
    assert conformity.source.value == "operator_declared"
    assert conformity.value == "declared"


def test_annex_viii_filled_values_still_map() -> None:
    entry = build_annex_viii_entry(
        capsule_root="sha256:root",
        operator_declared=dict.fromkeys(ANNEX_VIII_REQUIRED, "x"),
        capsule_evidence={"system_status": "sha256:abc"},
    )
    assert entry.unmapped_required == []
    status = next(f for f in entry.fields if f.name == "system_status")
    assert status.source.value == "capsule_evidence"
    assert status.evidence_ref == "sha256:abc"


def test_wrong_type_is_still_refused_not_dropped() -> None:
    with pytest.raises(ValueError):
        build_annex_viii_entry(
            capsule_root="sha256:root", operator_declared={"provider_name": 5}
        )


def test_supplied_helper() -> None:
    assert supplied({"a": "x"}, "a") is True
    assert supplied({"a": 0}, "a") is True  # not blank: left to model validation
    assert supplied({}, "a") is False
    assert supplied({"a": None}, "a") is False
    assert supplied({"a": " \t"}, "a") is False
