"""``guardrail_decision_digest`` drops nulls at every depth (ADR-0167 D6).

A decision with a detector serialised by ``model_dump()`` carries
``detector: {"name": ..., "version": None, "vendor": None}``. Only top-level
nulls were dropped from a mapping, so that mapping digested differently from
the decision it was dumped from, and ``verify_guardrail_link`` answered False
for the very decision a record references.
"""

from __future__ import annotations

from novafabric.frontier_safety import (
    ControlDecision,
    digest_ref,
    guardrail_decision_digest,
    verify_guardrail_link,
)
from novafabric.safety.decisions import DetectorProvenance, GuardrailDecision


def _guardrail(**kw: object) -> GuardrailDecision:
    base: dict[str, object] = {
        "decision_id": "gd-0001",
        "phase": "output",
        "disposition": "block",
        "decided_at": "2026-09-24T10:00:00Z",
        "detector": DetectorProvenance(name="llama-guard"),
    }
    base.update(kw)
    return GuardrailDecision(**base)  # type: ignore[arg-type]


def _control(ref: str) -> ControlDecision:
    return ControlDecision(
        protocol="trusted_monitor",
        decision="defer",
        governed_action_ref=digest_ref("action"),
        monitor_ref=digest_ref("monitor"),
        verdict_ref=digest_ref("verdict-log"),
        guardrail_decision_ref=ref,
    )


def test_full_dump_with_nested_nulls_digests_like_the_model() -> None:
    gd = _guardrail()
    dumped = gd.model_dump(mode="json")
    assert dumped["detector"]["version"] is None  # the nested null is present
    assert guardrail_decision_digest(dumped) == guardrail_decision_digest(gd)


def test_link_verifies_against_the_full_dump() -> None:
    gd = _guardrail()
    record = _control(guardrail_decision_digest(gd))
    assert verify_guardrail_link(record, gd.model_dump(mode="json")) is True


def test_a_different_nested_value_still_fails() -> None:
    gd = _guardrail()
    record = _control(guardrail_decision_digest(gd))
    other = gd.model_dump(mode="json")
    other["detector"]["version"] = "2.0"
    assert verify_guardrail_link(record, other) is False


def test_nulls_inside_lists_of_mappings_are_dropped_but_list_items_kept() -> None:
    with_nulls = {"decision_id": "gd-1", "tags": [{"a": 1, "b": None}, None]}
    without = {"decision_id": "gd-1", "tags": [{"a": 1}, None]}
    assert guardrail_decision_digest(with_nulls) == guardrail_decision_digest(without)
    # A null list item is content, not an absent field: it is not dropped.
    assert guardrail_decision_digest(with_nulls) != guardrail_decision_digest(
        {"decision_id": "gd-1", "tags": [{"a": 1}]}
    )


def test_the_caller_mapping_is_not_mutated() -> None:
    mapping = {"decision_id": "gd-1", "detector": {"name": "x", "version": None}}
    guardrail_decision_digest(mapping)
    assert mapping == {"decision_id": "gd-1", "detector": {"name": "x", "version": None}}
