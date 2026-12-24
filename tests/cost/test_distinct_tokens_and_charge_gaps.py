"""Distinct token counts and uncovered or repeated charges in ``nova cost estimate``.

Expected numbers are worked out from each provider's usage semantics:
OpenAI counts cached and reasoning tokens inside input and output; Anthropic
reports cache reads and writes outside input.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.cost.usage_breakdown import distinct_token_count
from novafabric.cost.usage_types import usage_from_anthropic, usage_from_openai


@pytest.fixture(autouse=True)
def _isolated_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)


def _call(system: str | None, usage: dict[str, Any] | None, **extra: Any) -> dict[str, Any]:
    record: dict[str, Any] = {"gen_ai.request.model": "m", **extra}
    if system is not None:
        record["gen_ai.system"] = system
    if usage is not None:
        record["nova.usage"] = usage
    return record


def _openai(**extra: Any) -> dict[str, Any]:
    usage = usage_from_openai(
        {
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150,
            "prompt_tokens_details": {"cached_tokens": 25},
            "completion_tokens_details": {"reasoning_tokens": 20},
        }
    )
    return _call("openai", usage, **extra)


def _anthropic(**extra: Any) -> dict[str, Any]:
    usage = usage_from_anthropic(
        {
            "input_tokens": 100,
            "output_tokens": 50,
            "cache_read_input_tokens": 25,
            "cache_creation_input_tokens": 10,
        }
    )
    return _call("anthropic", usage, **extra)


def test_openai_subsets_are_counted_once() -> None:
    assert distinct_token_count(_openai()) == (150, None)


def test_anthropic_cache_counters_are_added() -> None:
    assert distinct_token_count(_anthropic()) == (185, None)


def test_legacy_scalars_are_enough_for_openai_only() -> None:
    legacy = {"gen_ai.usage.input_tokens": 7, "gen_ai.usage.output_tokens": 0}
    assert distinct_token_count(_call("openai", None, **legacy)) == (7, None)
    assert distinct_token_count(_call("anthropic", None, **legacy)) == (
        None,
        "cache counters not captured",
    )


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        (_call(None, {"input_tokens": 1, "output_tokens": 1}), "unknown provider semantics"),
        (_call("vertex", {"input_tokens": 1, "output_tokens": 1}), "unknown provider semantics"),
        (_call("openai", None), "token counts not captured"),
        (
            # The capture hook writes 0/0 when the provider sent no usage.
            _call(
                "openai",
                None,
                **{"gen_ai.usage.input_tokens": 0, "gen_ai.usage.output_tokens": 0},
            ),
            "token counts not captured",
        ),
        (_call("openai", {"input_tokens": 1}), "token counts not captured"),
        (
            _call("openai", {"input_tokens": 1, "output_tokens": 1, "cached_tokens": 2}),
            "contradictory token counts",
        ),
        (
            _call("openai", {"input_tokens": 1, "output_tokens": 1, "reasoning_tokens": 2}),
            "contradictory token counts",
        ),
        (
            _call("openai", {"input_tokens": 1, "output_tokens": 1, "total_tokens": 9}),
            "contradictory token counts",
        ),
        (
            _call("anthropic", {"input_tokens": 1, "output_tokens": 1, "extra": {"x_tokens": 1}}),
            "unrecognised usage types",
        ),
    ],
)
def test_ambiguous_calls_are_unknown_with_a_reason(
    record: dict[str, Any], reason: str
) -> None:
    assert distinct_token_count(record) == (None, reason)


def _capsule(tmp_path: Path, *records: dict[str, Any]) -> Path:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    lines = [
        json.dumps({"model_call_id": f"c{i}", **record}) for i, record in enumerate(records)
    ]
    (capsule / "model-calls.jsonl").write_text("".join(line + "\n" for line in lines))
    return capsule


def _estimate(capsule: Path, *args: str) -> dict[str, Any]:
    result = CliRunner().invoke(app, ["cost", "estimate", str(capsule), "--format", "json", *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _catalog(tmp_path: Path, **types: float) -> Path:
    path = tmp_path / "pricing.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "models": [
                    {"model_id": "m", "pricing": {k: {"amount": v} for k, v in types.items()}}
                ],
            }
        )
    )
    return path


def test_mixed_providers_sum_per_call(tmp_path: Path) -> None:
    payload = _estimate(_capsule(tmp_path, _openai(), _anthropic()))
    assert payload["distinct_tokens"] == {
        "total": 335,
        "calls_counted": 2,
        "calls_unknown": 0,
        "unknown_reasons": {},
    }


def test_one_unknown_call_makes_the_total_unknown(tmp_path: Path) -> None:
    payload = _estimate(_capsule(tmp_path, _openai(), _call(None, None)))
    assert payload["distinct_tokens"] == {
        "total": None,
        "calls_counted": 1,
        "calls_unknown": 1,
        "unknown_reasons": {"unknown provider semantics": 1},
    }


def test_no_calls_is_unknown_not_zero(tmp_path: Path) -> None:
    capsule = tmp_path / "empty"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: no-calls\n", encoding="utf-8")
    assert _estimate(capsule)["distinct_tokens"]["total"] is None


def test_openai_subset_priced_separately_is_flagged(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path, input=1.0, output=2.0, cached=0.1, reasoning=2.0)
    payload = _estimate(_capsule(tmp_path, _openai()), "--pricing-catalog", str(catalog))
    (row,) = payload["rows"]
    # The amount is unchanged by the flag: every reported type at its own rate.
    assert row["amount"] == pytest.approx(0.1 + 0.1 + 0.0025 + 0.04)
    assert row["double_charged_usage_types"] == ["cached_tokens", "reasoning_tokens"]
    assert "uncharged_usage_types" not in row


def test_gaps_are_reported_when_the_requested_alias_was_priced(tmp_path: Path) -> None:
    call = _openai(**{"gen_ai.request.model": "m", "gen_ai.response.model": "m-2026-07-01"})
    twice = _catalog(tmp_path, input=1.0, output=2.0, cached=0.1)
    capsule = _capsule(tmp_path, call)
    (row,) = _estimate(capsule, "--pricing-catalog", str(twice))["rows"]
    assert row["model_id"] == "m-2026-07-01"
    assert row["double_charged_usage_types"] == ["cached_tokens"]

    no_output = _catalog(tmp_path, input=1.0)
    (row,) = _estimate(capsule, "--pricing-catalog", str(no_output))["rows"]
    assert row["uncharged_usage_types"] == ["output_tokens", "reasoning_tokens"]


def test_anthropic_cache_tokens_without_a_rate_are_flagged(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path, input=1.0, output=2.0)
    payload = _estimate(_capsule(tmp_path, _anthropic()), "--pricing-catalog", str(catalog))
    (row,) = payload["rows"]
    assert row["uncharged_usage_types"] == ["cache_write_tokens", "cached_tokens"]
    assert "double_charged_usage_types" not in row


def test_openai_subsets_without_their_own_rate_are_covered_by_the_parent(
    tmp_path: Path,
) -> None:
    catalog = _catalog(tmp_path, input=1.0, output=2.0)
    payload = _estimate(_capsule(tmp_path, _openai()), "--pricing-catalog", str(catalog))
    (row,) = payload["rows"]
    assert "uncharged_usage_types" not in row
    assert "double_charged_usage_types" not in row


def test_missing_output_rate_is_flagged(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path, input=1.0)
    payload = _estimate(_capsule(tmp_path, _openai()), "--pricing-catalog", str(catalog))
    assert payload["rows"][0]["uncharged_usage_types"] == ["output_tokens", "reasoning_tokens"]


def test_table_output_states_the_gaps(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path, input=1.0, output=2.0, cached=0.1)
    capsule = _capsule(tmp_path, _openai(), _anthropic())
    result = CliRunner().invoke(
        app, ["cost", "estimate", str(capsule), "--pricing-catalog", str(catalog)]
    )
    assert result.exit_code == 0, result.output
    assert "distinct tokens: 335" in result.output
    assert "charged twice: cached_tokens" in result.output
    assert "not charged: cache_write_tokens" in result.output


def test_estimate_does_not_modify_the_capsule(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, _openai())
    before = (capsule / "model-calls.jsonl").read_bytes()
    _estimate(capsule)
    assert (capsule / "model-calls.jsonl").read_bytes() == before
    assert [p.name for p in capsule.iterdir()] == ["model-calls.jsonl"]
