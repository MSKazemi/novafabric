"""Token usage-type breakdown projection (ADR-0132 D3/D4).

A pure descriptive projection over the ``usage_totals`` aggregate NovaFabric already writes to a
capsule manifest at finalize (:func:`novafabric.cost.usage_types.usage_totals_from_model_calls`). It
reports the **composition** of the reported usage categories — each one's share of their sum — plus
one ratio and factual booleans.

**The sum is not a token count.** ``counted_tokens`` adds every reported category, and providers
define some categories as parts of others: OpenAI counts ``cached_tokens`` inside the prompt and
``reasoning_tokens`` inside the completion, so both are added twice. Anthropic reports cache reads
and writes outside ``input_tokens``, so there they do not overlap. ``usage_totals`` records no
provider and may mix several, so the overlap cannot be removed here. ``counted_tokens`` is neither
a distinct nor a billable token count, and a ``composition`` share is a share of that sum.
``cached_read_ratio`` is literally ``cached_tokens / input_tokens``; it is the cached fraction of
the prompt only where cached tokens are part of ``input_tokens``, and can exceed 1.0 otherwise.

It honours the ADR-0132 **"absent != zero"** invariant: a usage type the provider never reported is
absent from the composition, never zero-filled, and ratios that cannot be computed are ``None``
(never a fabricated ``0.0``). It reports **token composition only** — there is deliberately no
cost/dollars field (pricing is ADR-0133) and no efficient/within-budget/verdict field.
``total_tokens`` is excluded from the composition so the provider's own aggregate is not
double-counted.

This slice is the pure statistic over a supplied ``usage_totals`` mapping; the CLI collector reads
it from the sealed capsule manifest.
"""
from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel

from novafabric.cost.pricing_catalog import measured_tokens, usage_incomplete
from novafabric.cost.usage_types import NAMED_USAGE_FIELDS

#: Named fields that are provider aggregates, excluded from composition (avoids double-counting).
_AGGREGATE_FIELDS: frozenset[str] = frozenset({"total_tokens"})

#: Named fields whose presence (> 0) means the call carried non-text modality.
_MULTIMODAL_FIELDS: tuple[str, ...] = (
    "audio_input_tokens",
    "audio_output_tokens",
    "image_input_tokens",
    "image_output_tokens",
)


class UsageBreakdown(BaseModel):
    """The breakdown. Every field but ``composition`` is None when nothing was reported:
    a capsule that recorded no usage is not a capsule that used no tokens."""

    counted_tokens: int | None  # sum of reported categories; can overlap (see module docstring)
    composition: dict[str, float]  # usage type -> share of counted_tokens (present types only)
    cached_read_ratio: float | None  # cached_tokens / input_tokens, None when not computable
    has_reasoning_tokens: bool | None
    is_multimodal: bool | None
    extra_total: int | None  # sum of the open ``extra`` map (0 when only it is absent)
    # Intentionally NO cost/usd/efficient/within_budget/verdict field — token composition only.


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def compute_usage_breakdown(usage_totals: Mapping[str, object]) -> UsageBreakdown:
    """Project a capsule's ``usage_totals`` into a descriptive token-composition breakdown.

    ``usage_totals`` is the manifest aggregate: named token fields present only when the provider
    reported them, plus an open ``extra`` map. The composition gives each present usage type's share
    of ``counted_tokens`` (named fields except ``total_tokens``, plus ``extra.<key>`` entries;
    categories can overlap). Absent types stay absent; when no category was reported the
    counts and flags are unknown (``None``), not zero.
    """
    counts: dict[str, int] = {}
    for field in NAMED_USAGE_FIELDS:
        if field in _AGGREGATE_FIELDS:
            continue
        count = _as_int(usage_totals.get(field))
        if count is not None:
            counts[field] = count

    extra = usage_totals.get("extra")
    extra_total = 0
    if isinstance(extra, Mapping):
        for key, value in extra.items():
            count = _as_int(value)
            if isinstance(key, str) and count is not None:
                counts[f"extra.{key}"] = count
                extra_total += count

    if not counts:
        return UsageBreakdown(
            counted_tokens=None,
            composition={},
            cached_read_ratio=None,
            has_reasoning_tokens=None,
            is_multimodal=None,
            extra_total=None,
        )

    counted_tokens = sum(counts.values())
    composition = (
        {k: counts[k] / counted_tokens for k in counts} if counted_tokens > 0 else {}
    )

    input_tokens = _as_int(usage_totals.get("input_tokens"))
    cached_tokens = _as_int(usage_totals.get("cached_tokens"))
    cached_read_ratio: float | None = None
    if input_tokens is not None and cached_tokens is not None and input_tokens > 0:
        cached_read_ratio = cached_tokens / input_tokens

    reasoning = _as_int(usage_totals.get("reasoning_tokens")) or 0
    is_multimodal = any((_as_int(usage_totals.get(f)) or 0) > 0 for f in _MULTIMODAL_FIELDS)

    return UsageBreakdown(
        counted_tokens=counted_tokens,
        composition=composition,
        cached_read_ratio=cached_read_ratio,
        has_reasoning_tokens=reasoning > 0,
        is_multimodal=is_multimodal,
        extra_total=extra_total,
    )


#: OpenAI reports these inside ``input_tokens`` / ``output_tokens``.
_INSIDE_INPUT = ("cached_tokens", "audio_input_tokens", "image_input_tokens")
_INSIDE_OUTPUT = ("reasoning_tokens", "audio_output_tokens", "image_output_tokens")


def distinct_token_count(record: Mapping[str, object]) -> tuple[int | None, str | None]:
    """Tokens one model call used, each counted once: ``(count, None)``.

    ``(None, reason)`` when the record does not establish it. The overlap between
    categories depends on the provider, so this works on one record with its
    ``gen_ai.system``, never on a ``usage_totals`` aggregate.
    """
    system = record.get("gen_ai.system")
    if system not in ("openai", "anthropic"):
        return None, "unknown provider semantics"
    block = record.get("nova.usage")
    usage: Mapping[str, object] = block if isinstance(block, Mapping) else {}
    if system == "anthropic" and not usage:
        return None, "cache counters not captured"

    legacy = [_as_int(record.get(f"gen_ai.usage.{f}")) for f in ("input_tokens", "output_tokens")]
    if not usage and not any(legacy):
        # No count, or the 0/0 an older capture hook wrote when the provider sent none.
        return None, "token counts not captured"
    input_tokens = _as_int(usage.get("input_tokens", legacy[0]))
    output_tokens = _as_int(usage.get("output_tokens", legacy[1]))
    if output_tokens is None:  # an embeddings call returns none: measured as 0
        output_tokens = measured_tokens(record)[1]
    if input_tokens is None or output_tokens is None or usage_incomplete(record):
        return None, "token counts not captured"

    def part(field: str) -> int:
        return _as_int(usage.get(field)) or 0

    if any(part(f) > output_tokens for f in _INSIDE_OUTPUT):
        return None, "contradictory token counts"
    if system == "anthropic":
        if usage.get("extra"):
            return None, "unrecognised usage types"
        outside = part("cached_tokens") + part("cache_write_tokens")
        return input_tokens + outside + output_tokens, None
    distinct = input_tokens + output_tokens
    total = _as_int(usage.get("total_tokens"))
    if any(part(f) > input_tokens for f in _INSIDE_INPUT) or total not in (None, distinct):
        return None, "contradictory token counts"
    return distinct, None
