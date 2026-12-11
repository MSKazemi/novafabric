"""The built-in Claude prices match the published list.

Source: https://platform.claude.com/docs/en/about-claude/pricing (read 2026-12-10), USD per
million tokens: base input, output, cache hit.
"""

from __future__ import annotations

import pytest

from novafabric.cost.interceptor import CostInterceptor
from novafabric.cost.pricing_catalog import builtin_entries

_PUBLISHED = {
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-fable-5-1": (10.00, 50.00, 0.25),
    "claude-fable-5": (10.00, 50.00, 1.00),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-opus-5": (5.00, 25.00, 0.50),
    "claude-opus-4-8": (5.00, 25.00, 0.50),
    "claude-opus-4-7": (5.00, 25.00, 0.50),
    "claude-opus-4-6": (5.00, 25.00, 0.50),
    "claude-opus-4-5": (5.00, 25.00, 0.50),
    "claude-opus-4-5-20251101": (5.00, 25.00, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
    "claude-sonnet-4-6": (3.00, 15.00, 0.30),
    "claude-sonnet-4-5": (3.00, 15.00, 0.30),
    "claude-haiku-4-5": (1.00, 5.00, 0.10),
    "claude-haiku-4-5-20251001": (1.00, 5.00, 0.10),
}


@pytest.fixture(autouse=True)
def _no_user_catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize("model", sorted(_PUBLISHED))
def test_each_token_kind_costs_the_published_price(model: str) -> None:
    input_price, output_price, cache_price = _PUBLISHED[model]
    million = 1_000_000

    assert CostInterceptor.is_priced(model)
    assert CostInterceptor._estimate_cost(model, million, 0) == pytest.approx(input_price)
    assert CostInterceptor._estimate_cost(model, 0, million) == pytest.approx(output_price)
    assert CostInterceptor._estimate_cost(model, 0, 0, million) == pytest.approx(cache_price)


def test_the_fallback_without_a_catalog_agrees(monkeypatch) -> None:
    def broken() -> None:
        raise RuntimeError("catalog unavailable")

    monkeypatch.setattr("novafabric.cost.pricing_catalog.load_merged_catalog", broken)

    cost = CostInterceptor._estimate_cost("claude-opus-5-5", 23, 4, 18003)

    assert cost == pytest.approx((23 * 4.00 + 4 * 20.00 + 18003 * 0.20) / 1_000_000)


def test_a_cache_price_is_set_only_where_cache_reads_are_billed_apart() -> None:
    """OpenAI counts cached tokens inside input tokens, so a second price would bill twice."""
    with_cache = {e.model_id for e in builtin_entries() if e.pricing.cached is not None}

    assert with_cache
    assert all(model.startswith("claude-") for model in with_cache)


def test_a_model_priced_by_prompt_length_is_not_given_one_flat_price() -> None:
    """Haiku 5.5 costs 5x more above 100k prompt tokens; the catalog cannot express that."""
    assert not CostInterceptor.is_priced("claude-haiku-5-5")
