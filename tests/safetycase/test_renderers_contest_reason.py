"""Safety-case renderers: a CONTESTED/UNKNOWN claim always shows a contest reason.

Each renderer printed ``contest_reason`` only when it was set, so a CONTESTED or
UNKNOWN claim without one (the compiler never sets a reason on UNKNOWN; a case file
loaded with ``nova safety-case render`` may omit it) rendered nothing after its state.
"""

from __future__ import annotations

import pytest

from novafabric.compliance.export.safety_case import NO_CONTEST_REASON, render_safety_case
from novafabric.safetycase.models import (
    BackingState,
    Claim,
    ClaimKind,
    ProducerInfo,
    ResidualRisk,
    ResidualRiskBasis,
    SafetyCase,
    Subject,
    SubjectKind,
)


def _case(
    root_state: BackingState,
    leaf_state: BackingState,
    *,
    root_reason: str | None = None,
    leaf_reason: str | None = None,
) -> SafetyCase:
    nodes = [
        Claim(
            id="C-root",
            statement="Root claim.",
            claim_kind=ClaimKind.COMPLIANCE,
            backing_state=root_state,
            children=["C-MEASURE-leaf"],
            contest_reason=root_reason,
        ),
        Claim(
            id="C-MEASURE-leaf",
            statement="Leaf claim.",
            claim_kind=ClaimKind.COMPLIANCE,
            backing_state=leaf_state,
            contest_reason=leaf_reason,
        ),
    ]
    return SafetyCase(
        case_id="01HXAY7M5JZ8R7K4P9DPBYK2WZ",
        created_at="2026-06-19T00:00:00+00:00",
        created_by=ProducerInfo(name="novafabric", version="0.1.0"),
        template_id="eu-ai-act-annex-iv-v0",
        subject=Subject(
            kind=SubjectKind.RUN_CAPSULE,
            run_ids=["01HXAY7M5JZ8R7K4P9DPBYK2WX"],
            capsule_hash="sha256:" + "a" * 64,
        ),
        top_claim_id="C-root",
        nodes=nodes,
        residual_risk=ResidualRisk(basis=ResidualRiskBasis.NOT_QUANTIFIED),
    ).with_case_hash()


_FORMATS = ["markdown", "annex-iv", "nist-rmf"]


@pytest.mark.parametrize("fmt", _FORMATS)
@pytest.mark.parametrize("state", [BackingState.CONTESTED, BackingState.UNKNOWN])
@pytest.mark.parametrize("blank", [None, "", "   "])
def test_contestable_leaf_without_reason_names_the_gap(fmt, state, blank) -> None:
    case = _case(BackingState.SUPPORTED, state, leaf_reason=blank)
    out = render_safety_case(case, fmt)
    assert out.count(NO_CONTEST_REASON) == 1


@pytest.mark.parametrize("fmt", _FORMATS)
@pytest.mark.parametrize("state", [BackingState.CONTESTED, BackingState.UNKNOWN])
def test_contestable_root_without_reason_names_the_gap(fmt, state) -> None:
    case = _case(state, BackingState.SUPPORTED)
    out = render_safety_case(case, fmt)
    assert out.count(NO_CONTEST_REASON) == 1


@pytest.mark.parametrize("fmt", _FORMATS)
def test_recorded_reason_is_shown_not_the_placeholder(fmt) -> None:
    case = _case(
        BackingState.CONTESTED,
        BackingState.CONTESTED,
        root_reason="Propagated from children.",
        leaf_reason="Agreement below threshold.",
    )
    out = render_safety_case(case, fmt)
    assert "Propagated from children." in out
    assert "Agreement below threshold." in out
    assert NO_CONTEST_REASON not in out


@pytest.mark.parametrize("fmt", _FORMATS)
@pytest.mark.parametrize("state", [BackingState.SUPPORTED, BackingState.UNSUPPORTED])
def test_non_contestable_claims_get_no_placeholder(fmt, state) -> None:
    out = render_safety_case(_case(state, state), fmt)
    assert NO_CONTEST_REASON not in out
    assert "contest reason" not in out.lower()


@pytest.mark.parametrize("fmt", _FORMATS)
def test_case_text_adds_no_markdown_blocks(fmt) -> None:
    case = _case(BackingState.SUPPORTED, BackingState.UNKNOWN, leaf_reason="why\n## Reason")
    text = "## Lead\n## Forged\r| a | b |\u2028<h2>Tag</h2>"
    nodes = [n.model_copy(update={"statement": text}) for n in case.nodes]
    out = render_safety_case(case.model_copy(update={"nodes": nodes}).with_case_hash(), fmt)
    starts = ("## Lead", "## Forged", "## Reason", "| a", "<h2")
    assert not [line for line in out.splitlines() if line.startswith(starts)]
    assert "<h2>" not in out
    assert "Forged | a | b |" in out  # the words are kept, on one line
