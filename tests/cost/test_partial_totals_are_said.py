"""A cost or token total that leaves something out must not look complete."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from novafabric.cli.cost import app
from novafabric.cost.pricing_catalog import cost_for_model_call_record, load_merged_catalog
from novafabric.policy._budget import budget_block_from_capsule
from novafabric.session.view import _member_cost

_CALL: dict[str, Any] = {
    "model_call_id": "a",
    "gen_ai.system": "openai",
    "gen_ai.request.model": "gpt-4o",
    "gen_ai.usage.input_tokens": 10,
    "gen_ai.usage.output_tokens": 10,
}
_NO_USAGE = {**_CALL, "gen_ai.usage.input_tokens": 0, "gen_ai.usage.output_tokens": 0}


def _capsule(*records: dict[str, Any]) -> Path:
    directory = Path(tempfile.mkdtemp())
    lines = "".join(json.dumps(r) + "\n" for r in records)
    (directory / "model-calls.jsonl").write_text(lines, encoding="utf-8")
    return directory


def test_zero_zero_without_a_usage_block_is_unpriced() -> None:
    catalog = load_merged_catalog()
    assert cost_for_model_call_record(_CALL, catalog) is not None
    assert cost_for_model_call_record(_NO_USAGE, catalog) is None


def test_zero_zero_without_a_usage_block_leaves_budget_tokens_unmeasured() -> None:
    assert budget_block_from_capsule(_capsule(_CALL))["measured"]["tokens"] is True
    block = budget_block_from_capsule(_capsule(_CALL, _NO_USAGE))
    assert block["tokens"] is None
    assert block["measured"]["tokens"] is False


def test_budget_total_counts_anthropic_cache_tokens() -> None:
    record = {
        **_CALL,
        "gen_ai.system": "anthropic",
        "nova.usage": {
            "input_tokens": 10,
            "output_tokens": 10,
            "cached_tokens": 900,
            "cache_write_tokens": 50,
        },
    }
    assert budget_block_from_capsule(_capsule(record))["tokens"]["total_tokens"] == 970
    openai = {**record, "gen_ai.system": "openai"}  # cached is inside input there
    assert budget_block_from_capsule(_capsule(openai))["tokens"]["total_tokens"] == 20


def test_estimate_says_when_calls_are_in_no_total() -> None:
    def run(*records: dict[str, Any], fmt: str) -> str:
        result = CliRunner().invoke(app, ["estimate", str(_capsule(*records)), "--format", fmt])
        assert result.exit_code == 0, result.output
        return result.output

    assert json.loads(run(_CALL, fmt="json"))["unpriced_calls"] == 0
    assert "partial:" not in run(_CALL, fmt="table")
    assert json.loads(run(_CALL, _NO_USAGE, fmt="json"))["unpriced_calls"] == 1
    assert "partial: 1 of 2 call(s)" in run(_CALL, _NO_USAGE, fmt="table")


def test_session_member_counts_calls_without_a_recorded_cost() -> None:
    priced = {**_CALL, "nova.cost": {"amount": 1.0, "currency": "USD"}}
    assert _member_cost(_capsule(priced)) == ({"USD": 1.0}, 0)
    assert _member_cost(_capsule(priced, _CALL)) == ({"USD": 1.0}, 1)
