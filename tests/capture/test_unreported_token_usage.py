"""A token count the provider did not send is unknown, not a measured zero."""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.cost.pricing_catalog import measured_tokens, tokens_incomplete, usage_incomplete
from novafabric.cost.usage_breakdown import distinct_token_count
from novafabric.policy._budget import _rollup_tokens
from novafabric.viewer.view import _model_call_row


def _record(input_tokens: int, output_tokens: int, **extra: Any) -> dict[str, Any]:
    return {
        "gen_ai.usage.input_tokens": input_tokens,
        "gen_ai.usage.output_tokens": output_tokens,
        **extra,
    }


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (_record(12, 3), (12, 3)),
        # An embeddings reply: its output really is zero.
        (_record(12, 0), (12, 0)),
        (_record(12, 0, **{"nova.usage": {"input_tokens": 12, "total_tokens": 12}}), (12, 0)),
        # The provider stated the zero.
        (_record(0, 7, **{"nova.usage": {"input_tokens": 0, "output_tokens": 7}}), (0, 7)),
    ],
)
def test_reported_counts_are_kept(record: dict[str, Any], expected: tuple[int, int]) -> None:
    assert measured_tokens(record) == expected
    assert not usage_incomplete(record)
    assert not tokens_incomplete(record)


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (_record(0, 0), (None, None)),  # 429, 500: nothing sent
        (_record(0, 40), (None, 40)),  # one count only, no nova.usage
        (_record(0, 40, **{"nova.usage": {"output_tokens": 40}}), (None, 40)),
        (_record(9, 0, **{"nova.usage": {"input_tokens": 9}}), (9, None)),
        (_record(9, 0, extensions={"io.novafabric.stream_complete": False}), (9, None)),
    ],
)
def test_unreported_counts_are_unknown(
    record: dict[str, Any], expected: tuple[int | None, int | None]
) -> None:
    assert measured_tokens(record) == expected
    assert usage_incomplete(record)
    assert tokens_incomplete(record)


def _bare(block: dict[str, int], **extra: Any) -> dict[str, Any]:
    """A record as capture writes it now: a scalar only for a reported count."""
    return {
        **{f"gen_ai.usage.{k}": v for k, v in block.items() if k != "total_tokens"},
        "nova.usage": block,
        **extra,
    }


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (_bare({}), (None, None)),
        (_bare({"input_tokens": 9}), (9, None)),
        (_bare({"output_tokens": 0}), (None, 0)),
        (_bare({"input_tokens": 9, "total_tokens": 20}), (9, None)),
    ],
)
def test_a_record_without_a_scalar_is_unknown(
    record: dict[str, Any], expected: tuple[int | None, int | None]
) -> None:
    assert measured_tokens(record) == expected
    assert usage_incomplete(record)


#: An embeddings reply: its total is its input, so it has no output to report.
_EMBEDDINGS = {"input_tokens": 12, "total_tokens": 12}


def test_an_embeddings_call_without_an_output_scalar_is_complete() -> None:
    record = _bare(_EMBEDDINGS, **{"gen_ai.system": "openai"})
    assert measured_tokens(record) == (12, 0)
    assert not usage_incomplete(record)
    assert distinct_token_count(record) == (12, None)
    assert _rollup_tokens([record]) == (
        {"input_tokens": 12, "output_tokens": 0, "total_tokens": 12},
        True,
    )


def test_a_call_named_embeddings_needs_no_output_count() -> None:
    record = _bare({"input_tokens": 12}, **{"gen_ai.operation.name": "embeddings"})
    assert not usage_incomplete(record)
    assert _rollup_tokens([record]) == (
        {"input_tokens": 12, "output_tokens": 0, "total_tokens": 12},
        True,
    )


def test_a_rollup_with_an_unreported_count_is_not_measured() -> None:
    assert _rollup_tokens([_bare({"input_tokens": 9})]) == (None, False)


def test_viewer_shows_no_count_for_a_failed_call() -> None:
    row = _model_call_row(_record(0, 0, status="error"))
    assert row["input_tokens"] is None
    assert row["output_tokens"] is None
