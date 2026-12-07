"""What ``counted_tokens`` is, checked against hand-computed provider totals.

The expected numbers below are worked out from each provider's own usage
semantics, not from NovaFabric code:

- OpenAI: ``cached_tokens`` is part of ``prompt_tokens`` and ``reasoning_tokens``
  is part of ``completion_tokens``; distinct tokens = prompt + completion.
- Anthropic: ``input_tokens`` excludes cache reads and writes; distinct tokens =
  input + cache_read + cache_creation + output.

``counted_tokens`` is the sum of the reported categories. It equals the distinct
count only when the categories happen not to overlap.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.cost.usage_breakdown import compute_usage_breakdown
from novafabric.cost.usage_types import (
    sum_usage_totals,
    usage_from_anthropic,
    usage_from_openai,
)

_OPENAI: dict[str, Any] = {
    "prompt_tokens": 100,
    "completion_tokens": 50,
    "total_tokens": 150,
    "prompt_tokens_details": {"cached_tokens": 25},
    "completion_tokens_details": {"reasoning_tokens": 20},
}
_OPENAI_DISTINCT = 100 + 50

_ANTHROPIC: dict[str, Any] = {
    "input_tokens": 100,
    "output_tokens": 50,
    "cache_read_input_tokens": 25,
    "cache_creation_input_tokens": 10,
}
_ANTHROPIC_DISTINCT = 100 + 25 + 10 + 50


def test_openai_subsets_are_summed_again() -> None:
    totals = usage_from_openai(_OPENAI)
    assert totals is not None
    breakdown = compute_usage_breakdown(totals)

    assert breakdown.counted_tokens == _OPENAI_DISTINCT + 25 + 20 == 195
    # A share is of that sum, so input is not 100/150 of it.
    assert breakdown.composition["input_tokens"] == pytest.approx(100 / 195)
    assert sum(breakdown.composition.values()) == pytest.approx(1.0)
    assert breakdown.cached_read_ratio == pytest.approx(25 / 100)


def test_anthropic_disjoint_counters_add_up() -> None:
    totals = usage_from_anthropic(_ANTHROPIC)
    assert totals is not None
    breakdown = compute_usage_breakdown(totals)

    assert breakdown.counted_tokens == _ANTHROPIC_DISTINCT == 185
    # Not the fraction of the prompt read from cache (that is 25 / 135).
    assert breakdown.cached_read_ratio == pytest.approx(25 / 100)


def test_anthropic_cached_read_ratio_can_exceed_one() -> None:
    totals = usage_from_anthropic(
        {"input_tokens": 50, "output_tokens": 10, "cache_read_input_tokens": 1000}
    )
    assert totals is not None
    assert compute_usage_breakdown(totals).cached_read_ratio == pytest.approx(20.0)


def test_unknown_extra_fields_are_summed_whatever_they_overlap() -> None:
    payload = dict(_OPENAI)
    payload["completion_tokens_details"] = {"accepted_prediction_tokens": 30}
    totals = usage_from_openai(payload)
    assert totals is not None
    breakdown = compute_usage_breakdown(totals)

    # Predicted-output tokens are part of completion_tokens, and are added again.
    assert breakdown.extra_total == 30
    assert breakdown.counted_tokens == _OPENAI_DISTINCT + 25 + 30


def test_mixed_providers_cannot_be_deduplicated_from_the_roll_up() -> None:
    blocks = [usage_from_openai(_OPENAI), usage_from_anthropic(_ANTHROPIC)]
    totals = sum_usage_totals([b for b in blocks if b is not None])
    assert totals is not None
    breakdown = compute_usage_breakdown(totals)

    assert breakdown.counted_tokens == 195 + 185
    distinct = _OPENAI_DISTINCT + _ANTHROPIC_DISTINCT
    assert breakdown.counted_tokens != distinct
    # The roll-up keeps no provider, so subtracting cached_tokens would be wrong
    # for the Anthropic half.
    assert breakdown.counted_tokens - totals["cached_tokens"] - 20 != distinct
    assert not {"provider", "gen_ai.system"} & set(totals)


def test_missing_fields_stay_missing() -> None:
    breakdown = compute_usage_breakdown({"cached_tokens": 25, "output_tokens": 5})
    assert breakdown.counted_tokens == 30
    assert set(breakdown.composition) == {"cached_tokens", "output_tokens"}
    assert breakdown.cached_read_ratio is None


def test_json_fields_are_unchanged(tmp_path: Path) -> None:
    doc = tmp_path / "usage.json"
    doc.write_text(json.dumps(usage_from_openai(_OPENAI)))
    result = CliRunner().invoke(app, ["cost", "usage-breakdown", str(doc), "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert set(payload) == {
        "counted_tokens",
        "composition",
        "cached_read_ratio",
        "has_reasoning_tokens",
        "is_multimodal",
        "extra_total",
    }
    assert payload["counted_tokens"] == 195


def test_text_output_does_not_present_the_sum_as_a_token_total(tmp_path: Path) -> None:
    doc = tmp_path / "usage.json"
    doc.write_text(json.dumps(usage_from_openai(_OPENAI)))
    result = CliRunner().invoke(app, ["cost", "usage-breakdown", str(doc)])

    assert result.exit_code == 0, result.output
    text = " ".join(result.output.split())
    assert "195 summed over reported categories" in text
    assert "can overlap" in text
    assert "not a distinct or billable token count" in text
    assert "cached_tokens / input_tokens: 25.0%" in text
    assert "counted token(s)" not in text
