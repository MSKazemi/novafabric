"""What a signed replay attestation supports depends on what the claim asks for.

Two claims read the attestation: ``C-record-integrity`` (clymer) asks only that a verified
attestation of this capsule exists and that the run was eligible for exact replay
(``replay_scope: eligibility``); ``C-annex-iv-13`` asks what the run did, which needs a
measured comparison (``replay_scope: equivalence``, the default). Signature verification is
unchanged: a record that does not back a claim is read, not rejected.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from _fidelity_blocks import agreeing_rows

from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import BackingState, InferenceType
from novafabric.safetycase.templates import iter_leaf_claims, load_template

from ._replay import write_replay
from .test_compiler import _capsule

_ELIGIBILITY = ("clymer-generic-v0", "C-record-integrity")
_EQUIVALENCE = ("eu-ai-act-annex-iv-v0", "C-annex-iv-13")


def _claim(tmp_path: Path, which: tuple[str, str], **record: Any) -> Any:
    cap = _capsule(tmp_path)
    pub = write_replay(cap, tmp_path / "keys", **record)
    case = SafetyCaseCompiler(replay_public_keys=[pub]).build(cap, which[0])
    claim = case.get_claim(which[1])
    assert claim is not None
    return claim


def _state(tmp_path: Path, which: tuple[str, str], **record: Any) -> BackingState:
    return _claim(tmp_path, which, **record).backing_state


# --- the claim kinds -----------------------------------------------------------------------


def test_the_template_claims_declare_what_they_ask_for() -> None:
    scopes = {
        (tpl, claim.id): claim.binding_spec.replay_scope
        for tpl in ("clymer-generic-v0", "eu-ai-act-annex-iv-v0", "nist-ai-rmf-v0")
        for claim in iter_leaf_claims(load_template(tpl))
        if claim.binding_spec and "replay_attestation" in claim.binding_spec.accepts
    }
    assert scopes == {
        ("clymer-generic-v0", "C-record-integrity"): "eligibility",
        ("eu-ai-act-annex-iv-v0", "C-annex-iv-13"): "equivalence",
    }


# --- an equivalence claim -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        pytest.param({}, BackingState.SUPPORTED, id="measured-comparison"),
        pytest.param({"match": "exact", "mode": "exact"}, BackingState.UNKNOWN, id="legacy-exact"),
        pytest.param(
            {"match": "not-compared", "mode": "exact"}, BackingState.UNKNOWN, id="eligibility-only"
        ),
        pytest.param(
            {"match": "semantic-match", "mode": "forensic"},
            BackingState.UNKNOWN,
            id="legacy-semantic-match-nothing-executed",
        ),
        pytest.param(
            {"fidelity": None}, BackingState.UNKNOWN, id="semantic-match-with-no-comparison"
        ),
        pytest.param(
            {"bind": False}, BackingState.UNKNOWN, id="legacy-comparison-with-no-binding"
        ),
        pytest.param(
            {"binding": {"scope": ["exit_code"]}},
            BackingState.UNKNOWN,
            id="scope-smaller-than-the-checks",
        ),
        pytest.param(
            {"fidelity": {**agreeing_rows(), "verdict": "failed"}},
            BackingState.UNKNOWN,
            id="comparison-did-not-complete",
        ),
        pytest.param({"match": "mismatch"}, BackingState.CONTESTED, id="mismatch"),
        pytest.param(
            {"fidelity": {**agreeing_rows(), "verdict": "diverged"}},
            BackingState.CONTESTED,
            id="diverged",
        ),
        pytest.param(
            {"fidelity": {**agreeing_rows(), "checks": [
                [r[0], False if r[0] == "exit_code" else r[1], r[2], r[3]]
                for r in agreeing_rows()["checks"]
            ]}},
            BackingState.CONTESTED,
            id="a-check-differs",
        ),
        pytest.param(
            {"binding": {"original_capsule_sha256": "ab" * 32}},
            BackingState.CONTESTED,
            id="bound-to-another-capsule",
        ),
        pytest.param(
            {"binding": {"original_run_id": "01HXSOMEOTHERRUN0000000"}},
            BackingState.CONTESTED,
            id="bound-to-another-run",
        ),
    ],
)
def test_an_equivalence_claim_needs_a_measured_comparison(
    tmp_path: Path, record: dict[str, Any], expected: BackingState
) -> None:
    claim = _claim(tmp_path, _EQUIVALENCE, **copy.deepcopy(record))
    assert claim.backing_state is expected
    if expected is BackingState.CONTESTED:
        assert claim.contest_reason


def test_a_supported_equivalence_claim_is_inductive(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    pub = write_replay(cap, tmp_path / "keys")
    case = SafetyCaseCompiler(replay_public_keys=[pub]).build(cap, _EQUIVALENCE[0])
    strategy = next(n for n in case.nodes if getattr(n, "id", "") == "A-annex-iv-13")
    assert strategy.inference_type is InferenceType.INDUCTIVE


# --- an eligibility claim: resolves as before ------------------------------------------------


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        pytest.param({"match": "exact", "mode": "exact"}, BackingState.SUPPORTED, id="legacy-exact"),
        pytest.param(
            {"match": "not-compared", "mode": "exact"},
            BackingState.SUPPORTED,
            id="exact-mode-eligibility",
        ),
        pytest.param({}, BackingState.SUPPORTED, id="measured-comparison"),
        pytest.param(
            {"match": "not-compared", "mode": "forensic"},
            BackingState.UNKNOWN,
            id="nothing-checked",
        ),
        # Before this series a forensic, semantic or intervention replay also signed
        # ``exact`` on reported success. That says nothing about exact-replay eligibility.
        pytest.param(
            {"match": "exact", "mode": "forensic"}, BackingState.UNKNOWN, id="exact-from-forensic"
        ),
        pytest.param(
            {"match": "exact", "mode": "semantic"}, BackingState.UNKNOWN, id="exact-from-semantic"
        ),
        pytest.param(
            {"match": "exact", "mode": "intervention"},
            BackingState.UNKNOWN,
            id="exact-from-intervention",
        ),
        pytest.param({"match": "exact", "mode": "mocked"}, BackingState.UNKNOWN, id="exact-from-mocked"),
        pytest.param({"match": "exact", "mode": None}, BackingState.UNKNOWN, id="exact-no-mode"),
        pytest.param(
            {"match": "not-compared", "mode": None}, BackingState.UNKNOWN, id="not-compared-no-mode"
        ),
        pytest.param(
            {"match": "semantic-match", "mode": "forensic"},
            BackingState.UNKNOWN,
            id="legacy-semantic-match-nothing-executed",
        ),
        pytest.param({"match": "mismatch"}, BackingState.CONTESTED, id="mismatch"),
        pytest.param(
            {"fidelity": {**agreeing_rows(), "verdict": "diverged"}},
            BackingState.CONTESTED,
            id="diverged",
        ),
    ],
)
def test_an_eligibility_claim_keeps_its_meaning(
    tmp_path: Path, record: dict[str, Any], expected: BackingState
) -> None:
    assert _state(tmp_path, _ELIGIBILITY, **copy.deepcopy(record)) is expected


def test_an_exact_attestation_still_counts_as_deductive_eligibility(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    pub = write_replay(cap, tmp_path / "keys", match="exact", mode="exact")
    case = SafetyCaseCompiler(replay_public_keys=[pub]).build(cap, _ELIGIBILITY[0])
    strategy = next(n for n in case.nodes if getattr(n, "id", "") == "A-replay")
    assert strategy.inference_type is InferenceType.DEDUCTIVE


# --- the wording separates the four things ----------------------------------------------------


def _text(tpl: str, strategy_id: str) -> str:
    template = load_template(tpl)

    def walk(claims: list[Any]) -> Any:
        for claim in claims:
            if claim.strategy is not None and claim.strategy.id == strategy_id:
                return claim.strategy
            found = walk(claim.children)
            if found is not None:
                return found
        return None

    strategy = walk(template.claims)
    assert strategy is not None
    return " ".join([strategy.strategy, *strategy.premises, *strategy.defeaters])


@pytest.mark.parametrize(
    ("tpl", "strategy"),
    [("clymer-generic-v0", "A-replay"), ("eu-ai-act-annex-iv-v0", "A-annex-iv-13")],
)
def test_the_replay_strategy_names_each_thing_it_does_and_does_not_show(
    tpl: str, strategy: str
) -> None:
    text = _text(tpl, strategy)
    for term in ("eligibility", "signature", "evidence integrity", "measured execution equivalence"):
        assert term in text.lower(), (term, text)
    assert "reported success" not in text
    assert "Replay match is not exact" not in text


def test_the_record_integrity_strategy_says_it_does_not_show_equivalence() -> None:
    text = _text("clymer-generic-v0", "A-replay").lower()
    assert "does not show" in text and "measured execution equivalence" in text


def test_the_record_integrity_premise_admits_a_stronger_comparison() -> None:
    text = _text("clymer-generic-v0", "A-replay").lower()
    assert "or a stronger measured comparison" in text


def test_the_annex_iv_strategy_requires_a_measured_comparison() -> None:
    text = _text("eu-ai-act-annex-iv-v0", "A-annex-iv-13").lower()
    assert "complete comparison" in text and "bound to" in text
