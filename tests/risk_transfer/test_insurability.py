# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""ADR-0170 P4 — NF-390 insurability-classification evidence.

The declared coverage map's class is copied, a signal the map does not name is
``unknown``, inputs fail closed, and :func:`verify_insurability` answers True
only for what it re-derived.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from novafabric.risk_transfer import (
    DeterminationFieldRejectedError,
    InconsistentClassificationError,
    Insurability,
    InvalidInsurabilityInputError,
    InvalidReferenceError,
    LossFeature,
    RecordedSignal,
    SignalClassification,
    UnboundedFieldError,
    build_insurability,
    parse_coverage_map,
    parse_signals,
    signals_from_loss_features,
    verify_insurability,
)
from novafabric.risk_transfer._guard import reject_determination_fields
from novafabric.risk_transfer.insurability import (
    MAX_EVIDENCE_REFS,
    MAX_MAP_BYTES,
    MAX_MAP_ENTRIES,
    MAX_SIGNALS,
    UNMAPPED_CLASS,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "risk-transfer"
MAP_BYTES = (FIXTURES / "insurability-map-valid.json").read_bytes()
SIGNALS_DOC = json.loads((FIXTURES / "insurability-signals-valid.json").read_text())

CLAUSE_AI = "sha256:" + "1" * 64
CLAUSE_CG4047 = "sha256:" + "4047" * 16
EVIDENCE_A = "sha256:" + "a" * 64
EVIDENCE_B = "sha256:" + "b" * 64


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _entry_ref(entry: dict[str, str]) -> str:
    """Recompute basis_ref independently of the module (canonical JSON, sorted, compact)."""
    return _sha256(json.dumps(entry, sort_keys=True, separators=(",", ":")).encode("ascii"))


def _map(entries: list[dict[str, Any]], **extra: Any) -> bytes:
    return json.dumps({"entries": entries, **extra}).encode("utf-8")


def _record() -> Insurability:
    return build_insurability(coverage_map=MAP_BYTES, signals=parse_signals(SIGNALS_DOC))


# ── classification ─────────────────────────────────────────────────────────


def test_declared_class_is_copied_and_cites_the_map_entry() -> None:
    record = _record()
    assert record.coverage_map_ref == _sha256(MAP_BYTES)
    by_signal = {c.signal: c for c in record.classifications}

    affirmative = by_signal["erroneous_output"]
    assert affirmative.coverage_class == "affirmative"
    assert affirmative.clause_ref == CLAUSE_AI
    assert affirmative.basis_ref == _entry_ref(
        {"signal": "erroneous_output", "class": "affirmative", "clause_ref": CLAUSE_AI}
    )
    assert affirmative.evidence_refs == [EVIDENCE_A]

    excluded = by_signal["generative_ai_output"]
    assert excluded.coverage_class == "excluded"
    assert excluded.clause_ref == CLAUSE_CG4047
    assert excluded.evidence_refs == [EVIDENCE_B]


def test_signal_absent_from_the_map_is_unknown_never_inferred() -> None:
    record = _record()
    unmapped = next(c for c in record.classifications if c.signal == "data_poisoning")
    # The map declares a `silent` entry for another signal; absence must not borrow it.
    assert unmapped.coverage_class == UNMAPPED_CLASS
    assert unmapped.basis_ref is None and unmapped.clause_ref is None


def test_silent_entry_without_clause_is_cited_without_clause() -> None:
    record = build_insurability(coverage_map=MAP_BYTES, signals=[{"signal": "run_failure"}])
    (item,) = record.classifications
    assert item.coverage_class == "silent"
    assert item.clause_ref is None
    assert item.basis_ref == _entry_ref({"signal": "run_failure", "class": "silent"})


def test_output_follows_recorded_signal_order() -> None:
    record = _record()
    assert [c.signal for c in record.classifications] == [
        "erroneous_output",
        "generative_ai_output",
        "data_poisoning",
    ]


def test_coverage_map_ref_binds_the_exact_bytes() -> None:
    reformatted = json.dumps(json.loads(MAP_BYTES)).encode("utf-8")
    assert reformatted != MAP_BYTES
    a = build_insurability(coverage_map=MAP_BYTES, signals=[{"signal": "run_failure"}])
    b = build_insurability(coverage_map=reformatted, signals=[{"signal": "run_failure"}])
    assert a.coverage_map_ref != b.coverage_map_ref
    assert a.classifications == b.classifications


def test_no_signals_is_an_empty_record_not_an_error() -> None:
    record = build_insurability(coverage_map=MAP_BYTES)
    assert record.classifications == []
    assert record.class_counts() == {"affirmative": 0, "silent": 0, "excluded": 0, "unknown": 0}


def test_class_counts() -> None:
    assert _record().class_counts() == {
        "affirmative": 1,
        "silent": 0,
        "excluded": 1,
        "unknown": 1,
    }


def test_dump_uses_the_spec_key_class_and_round_trips() -> None:
    record = _record()
    body = record.model_dump(mode="json", by_alias=True, exclude_none=True)
    first = body["classifications"][0]
    assert first["class"] == "affirmative" and "coverage_class" not in first
    assert Insurability.model_validate(body) == record


def test_record_carries_no_determination_field() -> None:
    body = _record().model_dump(mode="json", by_alias=True)
    reject_determination_fields(body)  # raises on a verdict-shaped key
    assert set(body) == {"schema_version", "coverage_map_ref", "classifications"}
    assert set(body["classifications"][0]) == {
        "signal",
        "class",
        "basis_ref",
        "clause_ref",
        "evidence_refs",
    }


def test_guard_would_catch_a_verdict_key() -> None:
    """Non-vacuity for the test above: the guard does reject a verdict key."""
    with pytest.raises(DeterminationFieldRejectedError):
        reject_determination_fields({"is_covered": True})


# ── fail-closed map input ─────────────────────────────────────────────────


def test_map_may_not_declare_unknown() -> None:
    raw = (FIXTURES / "insurability-map-invalid-unknown-class.json").read_bytes()
    with pytest.raises(InvalidInsurabilityInputError, match="reserved"):
        build_insurability(coverage_map=raw)


def test_duplicate_map_signal_is_refused() -> None:
    raw = (FIXTURES / "insurability-map-invalid-duplicate.json").read_bytes()
    with pytest.raises(InvalidInsurabilityInputError, match="more than once"):
        build_insurability(coverage_map=raw)


def test_misspelt_map_key_is_refused_not_ignored() -> None:
    raw = (FIXTURES / "insurability-map-invalid-misspelt-key.json").read_bytes()
    with pytest.raises(ValidationError):
        build_insurability(coverage_map=raw, signals=[{"signal": "erroneous_output"}])


def test_unknown_entry_key_is_refused() -> None:
    raw = _map([{"signal": "erroneous_output", "class": "affirmative", "is_covered": True}])
    with pytest.raises(ValidationError):
        build_insurability(coverage_map=raw)


def test_empty_map_is_refused() -> None:
    with pytest.raises(ValidationError):
        build_insurability(coverage_map=_map([]))


@pytest.mark.parametrize("raw", [b"", b"{not json", b"\xff\xfe"])
def test_non_json_map_is_a_named_error(raw: bytes) -> None:
    with pytest.raises(InvalidInsurabilityInputError, match="not valid JSON"):
        build_insurability(coverage_map=raw)


def test_map_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(InvalidInsurabilityInputError, match="JSON object"):
        build_insurability(coverage_map=b"[]")


def test_deeply_nested_map_is_a_named_error_not_a_recursion_crash() -> None:
    raw = b"[" * 100_000 + b"]" * 100_000
    with pytest.raises(InvalidInsurabilityInputError, match="nested too deeply"):
        build_insurability(coverage_map=raw)


def test_non_digest_clause_ref_is_refused() -> None:
    raw = _map([{"signal": "erroneous_output", "class": "affirmative", "clause_ref": "Sec. 4(b)"}])
    with pytest.raises(InvalidReferenceError):
        build_insurability(coverage_map=raw)


def test_uppercase_signal_label_is_refused() -> None:
    with pytest.raises(ValidationError):
        build_insurability(coverage_map=_map([{"signal": "Erroneous", "class": "silent"}]))


def test_unknown_class_value_is_refused() -> None:
    with pytest.raises(ValidationError):
        build_insurability(coverage_map=_map([{"signal": "x", "class": "covered"}]))


def test_oversize_map_bytes_are_refused() -> None:
    with pytest.raises(UnboundedFieldError):
        build_insurability(coverage_map=b" " * (MAX_MAP_BYTES + 1))


def test_too_many_map_entries_are_refused() -> None:
    entries = [{"signal": f"s{i}", "class": "silent"} for i in range(MAX_MAP_ENTRIES + 1)]
    with pytest.raises(UnboundedFieldError):
        build_insurability(coverage_map=_map(entries))


def test_map_at_the_entry_cap_is_accepted() -> None:
    entries = [{"signal": f"s{i}", "class": "silent"} for i in range(MAX_MAP_ENTRIES)]
    assert len(parse_coverage_map({"entries": entries}).entries) == MAX_MAP_ENTRIES


# ── fail-closed signal input ──────────────────────────────────────────────


def test_parse_signals_accepts_a_list_or_an_object() -> None:
    as_list = parse_signals(SIGNALS_DOC["signals"])
    as_object = parse_signals(SIGNALS_DOC)
    assert as_list == as_object and len(as_list) == 3


def test_parse_signals_refuses_unknown_top_level_key() -> None:
    with pytest.raises(InvalidInsurabilityInputError, match="unknown key"):
        parse_signals({"signal": []})


def test_parse_signals_refuses_duplicates() -> None:
    with pytest.raises(InvalidInsurabilityInputError, match="more than once"):
        parse_signals([{"signal": "a"}, {"signal": "a", "evidence_refs": [EVIDENCE_A]}])


@pytest.mark.parametrize("doc", [None, "a", 3, {"signals": {"a": 1}}])
def test_parse_signals_refuses_wrong_shape(doc: Any) -> None:
    with pytest.raises(InvalidInsurabilityInputError):
        parse_signals(doc)


def test_parse_signals_refuses_unknown_entry_key() -> None:
    with pytest.raises(ValidationError):
        parse_signals([{"signal": "a", "narrative": "the agent leaked"}])


def test_too_many_signals_are_refused() -> None:
    with pytest.raises(UnboundedFieldError):
        parse_signals([{"signal": f"s{i}"} for i in range(MAX_SIGNALS + 1)])


def test_too_many_evidence_refs_are_refused() -> None:
    with pytest.raises(UnboundedFieldError):
        RecordedSignal(signal="a", evidence_refs=[EVIDENCE_A] * (MAX_EVIDENCE_REFS + 1))


def test_build_refuses_duplicate_signals_passed_directly() -> None:
    with pytest.raises(InvalidInsurabilityInputError, match="more than once"):
        build_insurability(
            coverage_map=MAP_BYTES, signals=[{"signal": "run_failure"}, {"signal": "run_failure"}]
        )


# ── record consistency ────────────────────────────────────────────────────


def test_unknown_with_a_basis_is_inconsistent() -> None:
    with pytest.raises(InconsistentClassificationError):
        SignalClassification.model_validate(
            {"signal": "a", "class": "unknown", "basis_ref": EVIDENCE_A}
        )


def test_unknown_with_a_clause_is_inconsistent() -> None:
    with pytest.raises(InconsistentClassificationError):
        SignalClassification.model_validate(
            {"signal": "a", "class": "unknown", "clause_ref": EVIDENCE_A}
        )


def test_declared_class_without_a_basis_is_inconsistent() -> None:
    with pytest.raises(InconsistentClassificationError):
        SignalClassification.model_validate({"signal": "a", "class": "excluded"})


def test_record_with_a_signal_classified_twice_is_refused() -> None:
    item = {"signal": "a", "class": "unknown"}
    with pytest.raises(InconsistentClassificationError):
        Insurability.model_validate(
            {"coverage_map_ref": _sha256(MAP_BYTES), "classifications": [item, item]}
        )


def test_record_refuses_a_verdict_key() -> None:
    body = _record().model_dump(mode="json", by_alias=True)
    body["classifications"][0]["is_covered"] = True
    with pytest.raises(ValidationError):
        Insurability.model_validate(body)


# ── signals from recorded loss features ───────────────────────────────────


def test_loss_features_that_record_an_occurrence_become_signals() -> None:
    digest = "sha256:" + "c" * 64
    features = [
        LossFeature(feature="guardrail_trip", kind="guardrail_trip", count=0),
        LossFeature(feature="run_failure", kind="failure_mode", count=1, value_digest=digest),
        LossFeature(feature="tool_error", kind="tool_error_rate", count=3, denominator=10),
    ]
    signals = signals_from_loss_features(features)
    assert [s.signal for s in signals] == ["run_failure", "tool_error"]
    assert signals[0].evidence_refs == [digest]
    assert signals[1].evidence_refs == []


def test_recorded_zero_is_not_a_signal() -> None:
    features = [LossFeature(feature="guardrail_trip", kind="guardrail_trip", count=0)]
    assert signals_from_loss_features(features) == []


def test_digest_only_feature_is_a_signal() -> None:
    digest = "sha256:" + "d" * 64
    features = [LossFeature(feature="drift", kind="deviation", value_digest=digest)]
    assert signals_from_loss_features(features) == [
        RecordedSignal(signal="drift", evidence_refs=[digest])
    ]


def test_same_feature_in_several_windows_is_one_signal() -> None:
    d1, d2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64
    features = [
        LossFeature(feature="run_failure", kind="failure_mode", count=1, value_digest=d, window=w)
        for d, w in ((d1, "a"), (d2, "b"), (d1, "c"))
    ]
    assert signals_from_loss_features(features) == [
        RecordedSignal(signal="run_failure", evidence_refs=[d1, d2])
    ]


def test_feature_name_that_is_not_a_label_is_refused() -> None:
    features = [LossFeature(feature="Run Failure", kind="failure_mode", count=1)]
    with pytest.raises(ValueError):
        signals_from_loss_features(features)


# ── verification (fail-closed, A23) ───────────────────────────────────────


def test_genuine_record_verifies_and_tampered_one_does_not() -> None:
    record = _record()
    genuine = verify_insurability(record, MAP_BYTES)
    assert genuine.verified is True and genuine.failures == []

    body = record.model_dump(mode="json", by_alias=True)
    # Re-label the excluded signal affirmative. It stays internally consistent
    # (it still cites a basis), so only re-derivation can catch it.
    body["classifications"][1]["class"] = "affirmative"
    tampered = verify_insurability(body, MAP_BYTES)
    assert tampered.verified is False
    assert [f.code for f in tampered.failures] == ["classification_mismatch"]
    assert "generative_ai_output" in tampered.failures[0].detail


def test_a_forged_basis_ref_does_not_verify() -> None:
    body = _record().model_dump(mode="json", by_alias=True)
    body["classifications"][0]["basis_ref"] = "sha256:" + "e" * 64
    result = verify_insurability(body, MAP_BYTES)
    assert result.verified is False
    assert result.failures[0].code == "classification_mismatch"


def test_a_different_map_does_not_verify() -> None:
    other = _map([{"signal": "erroneous_output", "class": "excluded"}])
    result = verify_insurability(_record(), other)
    assert result.verified is False
    assert [f.code for f in result.failures] == ["map_ref_mismatch"]


def test_an_empty_record_has_nothing_to_verify() -> None:
    record = build_insurability(coverage_map=MAP_BYTES)
    result = verify_insurability(record, MAP_BYTES)
    assert result.verified is False
    assert [f.code for f in result.failures] == ["nothing_to_verify"]


@pytest.mark.parametrize(
    "record",
    [
        {},
        {"coverage_map_ref": "not-a-digest", "classifications": []},
        {
            "coverage_map_ref": "sha256:" + "0" * 64,
            "classifications": [{"signal": "a", "class": "unknown", "basis_ref": EVIDENCE_A}],
        },
    ],
)
def test_a_malformed_record_is_reported_never_raised(record: dict[str, Any]) -> None:
    result = verify_insurability(record, MAP_BYTES)
    assert result.verified is False
    assert [f.code for f in result.failures] == ["record_invalid"]


def test_a_bound_but_invalid_map_does_not_verify() -> None:
    bad_map = b'{"entries": []}'
    record = {
        "coverage_map_ref": _sha256(bad_map),
        "classifications": [{"signal": "a", "class": "unknown"}],
    }
    result = verify_insurability(record, bad_map)
    assert result.verified is False
    assert [f.code for f in result.failures] == ["map_invalid"]


def test_a_non_bytes_map_does_not_verify() -> None:
    result = verify_insurability(_record(), MAP_BYTES.decode("utf-8"))  # type: ignore[arg-type]
    assert result.verified is False
    assert result.failures[0].code == "map_invalid"
