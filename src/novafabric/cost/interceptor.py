"""CostInterceptor: extract CostFacet from OpenAI and Anthropic SDK responses.

cap-002 / ADR-0066.  Prices are estimates; actual billing may differ.
"""

from __future__ import annotations

import logging

from novafabric.cost.usage_types import usage_from_anthropic, usage_from_openai
from novafabric.schemas.event_schema import CostFacet

log = logging.getLogger(__name__)

#: The only currency the ``*_usd`` cost figures are computed in (no FX conversion).
USD = "USD"


class CostInterceptor:
    """Wraps OpenAI and Anthropic clients to extract CostFacet from usage.

    Prices are per-1k-token pairs (input, output).  All values are estimates;
    actual billing may differ.  cap-002 / ADR-0066.
    """

    PRICE_TABLE: dict[str, tuple[float, float]] = {
        # (input_price_per_1k_tokens, output_price_per_1k_tokens)
        # Anthropic, from the published price list read 2026-12-10:
        # https://platform.claude.com/docs/en/about-claude/pricing
        # Claude Haiku 5.5 is left out on purpose: its price depends on the prompt
        # length (5x above 100k tokens), which this table cannot express, so it
        # stays unpriced instead of being under-reported.
        "claude-fable-5-2": (0.008, 0.04),
        "claude-fable-5-1": (0.01, 0.05),
        "claude-fable-5": (0.01, 0.05),
        "claude-opus-5-5": (0.004, 0.02),
        "claude-opus-5": (0.005, 0.025),
        "claude-opus-4-8": (0.005, 0.025),
        "claude-opus-4-7": (0.005, 0.025),
        "claude-opus-4-6": (0.005, 0.025),
        "claude-opus-4-5": (0.005, 0.025),
        "claude-opus-4-5-20251101": (0.005, 0.025),
        "claude-opus-4": (0.015, 0.075),
        "claude-sonnet-5-5": (0.002, 0.01),
        "claude-sonnet-5": (0.002, 0.01),
        "claude-sonnet-4-6": (0.003, 0.015),
        "claude-sonnet-4-5": (0.003, 0.015),
        "claude-haiku-4-5": (0.001, 0.005),
        "claude-haiku-4-5-20251001": (0.001, 0.005),
        "claude-haiku-4": (0.0008, 0.004),
        # Anthropic Claude 3.x (versioned API IDs)
        "claude-3-7-sonnet-20250219": (0.003, 0.015),
        "claude-3-5-sonnet-20241022": (0.003, 0.015),
        "claude-3-5-haiku-20241022": (0.0008, 0.004),
        "claude-3-opus-20240229": (0.015, 0.075),
        "claude-3-haiku-20240307": (0.00025, 0.00125),
        # Legacy short names (still seen in some SDK wrappers)
        "claude-3-5-sonnet": (0.003, 0.015),
        "claude-3-opus": (0.015, 0.075),
        "claude-3-haiku": (0.00025, 0.00125),
        # OpenAI GPT (2024-2025)
        "gpt-4o": (0.0025, 0.01),
        "gpt-4o-2024-11-20": (0.0025, 0.01),
        "gpt-4o-mini": (0.00015, 0.0006),
        "gpt-4o-mini-2024-07-18": (0.00015, 0.0006),
        "gpt-4-turbo": (0.01, 0.03),
        # OpenAI o-series
        "o1": (0.015, 0.06),
        "o1-2024-12-17": (0.015, 0.06),
        "o1-mini": (0.0011, 0.0044),
        "o3-mini": (0.0011, 0.0044),
    }

    #: Cache-read price per 1k tokens. Only models whose provider reports cache
    #: reads **outside** ``input_tokens`` belong here (Anthropic does; OpenAI
    #: counts them inside, so a second price would bill them twice).
    CACHE_READ_PRICE_TABLE: dict[str, float] = {
        "claude-fable-5-2": 0.0002,
        "claude-fable-5-1": 0.00025,
        "claude-fable-5": 0.001,
        "claude-opus-5-5": 0.0002,
        "claude-opus-5": 0.0005,
        "claude-opus-4-8": 0.0005,
        "claude-opus-4-7": 0.0005,
        "claude-opus-4-6": 0.0005,
        "claude-opus-4-5": 0.0005,
        "claude-opus-4-5-20251101": 0.0005,
        "claude-sonnet-5-5": 0.0001,
        "claude-sonnet-5": 0.0002,
        "claude-sonnet-4-6": 0.0003,
        "claude-sonnet-4-5": 0.0003,
        "claude-haiku-4-5": 0.0001,
        "claude-haiku-4-5-20251001": 0.0001,
    }

    @classmethod
    def _estimate_cost(
        cls,
        model: str,
        input_tokens: int,
        completion_tokens: int,
        cached_tokens: int = 0,
    ) -> float:
        """Return estimated cost in USD.  Returns 0.0 for unknown models.

        Also 0.0 (and :meth:`is_priced` ``False``) for a model whose catalog price
        is in another currency: NovaFabric converts no currency.

        Consults the local model-pricing catalog (ADR-0133) merged over
        ``PRICE_TABLE``: a user/project/explicit catalog entry overrides the
        built-in price; with no catalog files on disk the merged catalog is
        exactly ``PRICE_TABLE`` and the figures are unchanged. Pricing must
        never fail a capture, so any catalog error falls back to the legacy
        built-in-table math.
        """
        try:
            from novafabric.cost import (  # noqa: PLC0415 — avoid import cycle
                pricing_catalog,
            )

            catalog = pricing_catalog.load_merged_catalog()
            resolved = pricing_catalog.resolve_entry(catalog, model)
            if resolved is not None:
                if resolved.entry.currency != USD:
                    # The figure is labelled USD everywhere downstream
                    # (cost_usd_estimated, ClickHouse cost_usd). With no rate
                    # with provenance there is no USD figure: unpriced, never the
                    # foreign amount relabelled (review misc-2-02). Not the
                    # built-in USD price either: the operator overrode it.
                    return 0.0
                return pricing_catalog.price_usage(
                    resolved.entry,
                    {
                        "input": input_tokens,
                        "output": completion_tokens,
                        "cached": cached_tokens,
                    },
                )
        except Exception as exc:  # noqa: BLE001 — pricing must never fail a capture
            log.debug("pricing catalog unavailable, using built-in table: %s", exc)
        prices = cls.PRICE_TABLE.get(model)
        if prices is None:
            return 0.0
        input_price, output_price = prices
        return (
            (input_tokens / 1000.0) * input_price
            + (completion_tokens / 1000.0) * output_price
            + (cached_tokens / 1000.0) * cls.CACHE_READ_PRICE_TABLE.get(model, 0.0)
        )

    @classmethod
    def is_priced(cls, model: str) -> bool:
        """Whether a price is actually known for *model* (ADR-0234 D2).

        The companion to :meth:`_estimate_cost`, which returns **0.0 for unknown
        models** — a deliberate choice, because pricing must never fail a
        capture. The cost of that choice is that an unpriced call and a free call
        are indistinguishable downstream, and a `sum()` over them reports an
        unpriced run as **$0.00, read by an operator as free**. That contradicts
        the Run Capsule schema's own invariant: absent per-call fields are
        *"skipped, never counted as 0"*, and a null cost means unpriced, not free.

        This does not change ``_estimate_cost``'s contract — it is on the capture
        hot path and every caller depends on it returning a float. It lets an
        **aggregate** tell the two apart and refuse or qualify accordingly.

        Any catalog error answers ``False``: "we could not establish a price" is
        the honest reading of a failed lookup, and over-reporting coverage is the
        error that produces a wrong number rather than a visible gap.
        """
        try:
            from novafabric.cost import (  # noqa: PLC0415 — avoid import cycle
                pricing_catalog,
            )

            catalog = pricing_catalog.load_merged_catalog()
            resolved = pricing_catalog.resolve_entry(catalog, model)
            if resolved is not None:
                # Only a USD price yields the USD figure _estimate_cost reports.
                return resolved.entry.currency == USD
        except Exception as exc:  # noqa: BLE001 — mirror _estimate_cost's tolerance
            log.debug("pricing catalog unavailable while checking coverage: %s", exc)
        return model in cls.PRICE_TABLE

    @classmethod
    def extract_from_openai_response(cls, response: object, model: str) -> CostFacet:
        """Extract CostFacet from an OpenAI Chat Completion response object.

        Accepts both real SDK objects and plain dicts (for testing).
        """
        if isinstance(response, dict):
            usage = response.get("usage", {})
            input_tokens = int(usage.get("prompt_tokens", 0))
            completion_tokens = int(usage.get("completion_tokens", 0))
            cached_tokens = int(
                usage.get("prompt_tokens_details", {}).get("cached_tokens", 0)
            )
        else:
            usage = getattr(response, "usage", None)
            if usage is None:
                input_tokens = completion_tokens = cached_tokens = 0
            else:
                input_tokens = int(getattr(usage, "prompt_tokens", 0))
                completion_tokens = int(getattr(usage, "completion_tokens", 0))
                details = getattr(usage, "prompt_tokens_details", None)
                cached_tokens = int(
                    getattr(details, "cached_tokens", 0) if details else 0
                )

        return CostFacet(
            model_id=model,
            provider="openai",
            input_tokens=input_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            cost_usd_estimated=cls._estimate_cost(
                model, input_tokens, completion_tokens, cached_tokens
            ),
            # ADR-0132: full usage-type breakdown, verbatim; None when absent.
            usage=usage_from_openai(usage),
        )

    @classmethod
    def extract_from_anthropic_response(cls, response: object, model: str) -> CostFacet:
        """Extract CostFacet from an Anthropic Message response object.

        Accepts both real SDK objects and plain dicts (for testing).
        """
        if isinstance(response, dict):
            usage = response.get("usage", {})
            input_tokens = int(usage.get("input_tokens", 0))
            completion_tokens = int(usage.get("output_tokens", 0))
            cached_tokens = int(usage.get("cache_read_input_tokens", 0))
        else:
            usage = getattr(response, "usage", None)
            if usage is None:
                input_tokens = completion_tokens = cached_tokens = 0
            else:
                input_tokens = int(getattr(usage, "input_tokens", 0))
                completion_tokens = int(getattr(usage, "output_tokens", 0))
                cached_tokens = int(getattr(usage, "cache_read_input_tokens", 0))

        return CostFacet(
            model_id=model,
            provider="anthropic",
            input_tokens=input_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            cost_usd_estimated=cls._estimate_cost(
                model, input_tokens, completion_tokens, cached_tokens
            ),
            # ADR-0132: full usage-type breakdown, verbatim; None when absent.
            usage=usage_from_anthropic(usage),
        )
