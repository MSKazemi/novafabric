"""The query parser's regexes reject long malformed text in linear time.

Each case below is a shape that used to make a backtracking regex take
polynomial time (``ratio(`` plus a few hundred blanks ran for many seconds).
The budget is generous for a slow CI runner; the fixed parser takes
milliseconds. The rest of the file pins that valid input still parses the same.
"""

from __future__ import annotations

import time

import pytest

from novafabric.query import QueryParseError
from novafabric.query.parser import parse_predicate, parse_select_item, parse_where

_BUDGET_S = 2.0
_N = 50_000


def _elapsed(fn: object, *args: object) -> float:
    started = time.perf_counter()
    try:
        fn(*args)  # type: ignore[operator]
    except QueryParseError:
        pass
    return time.perf_counter() - started


@pytest.mark.parametrize(
    "text",
    [
        "ratio(" + " " * _N,
        "ratio(" + " " * _N + ",",
        "ratio(a" + " " * _N + ", b" + " " * _N,
    ],
    ids=["open-paren-then-blanks", "blanks-then-comma", "blanks-in-both-operands"],
)
def test_a_malformed_select_item_is_rejected_quickly(text: str) -> None:
    assert _elapsed(parse_select_item, text) < _BUDGET_S


@pytest.mark.parametrize(
    "text",
    [
        "asset = x" + " " * _N + "\ny",
        "asset =" + " " * _N + "x\n\ny",
        "asset = " + "x " * _N + "\ny",
    ],
    ids=["value-blanks-second-line", "leading-blanks-second-line", "spaced-words"],
)
def test_a_malformed_predicate_is_rejected_quickly(text: str) -> None:
    assert _elapsed(parse_predicate, text) < _BUDGET_S
    with pytest.raises(QueryParseError, match="invalid filter predicate"):
        parse_predicate(text)


@pytest.mark.parametrize(
    "text",
    ["asset = a" + " " * _N + "b", "asset = a" + " and x" * _N],
    ids=["blanks-inside-value", "repeated-connector"],
)
def test_the_connector_check_is_quick(text: str) -> None:
    assert _elapsed(parse_predicate, text) < _BUDGET_S


def test_a_long_run_of_blanks_in_where_is_split_quickly() -> None:
    assert _elapsed(parse_where, " " * _N) < _BUDGET_S
    assert _elapsed(parse_where, "asset = a" + " " * _N + "model = b") < _BUDGET_S


# --- behaviour is unchanged for valid and ordinary invalid input -------------


def test_ratio_operands_are_stripped_and_nested_calls_kept() -> None:
    agg = parse_select_item("  ratio(  sum(cost)  ,  count()  )   AS  cpr  ")
    assert (agg.numerator, agg.denominator, agg.alias) == ("sum(cost)", "count()", "cpr")
    agg = parse_select_item("ratio(sum(cost),count())")
    assert agg.alias == "ratio(sum(cost), count())"


@pytest.mark.parametrize(
    ("text", "op", "value"),
    [
        ("asset = summarizer", "=", "summarizer"),
        ("  asset!=x  ", "!=", "x"),
        ("status <= 5", "<=", "5"),
        ("status>=5", ">=", "5"),
        ("model = 'gpt 4o'", "=", "gpt 4o"),
        ("asset =\n  summarizer\n", "=", "summarizer"),
    ],
)
def test_a_comparison_parses_as_before(text: str, op: str, value: str) -> None:
    pred = parse_predicate(text)
    assert (pred.op, pred.value) == (op, value)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("asset = a\nb", "invalid filter predicate"),
        ("asset = ", "empty filter value"),
        ("asset = ''", "empty filter value"),
        # A missing value after "<=" or ">=" was read as "< '='"; it is refused now.
        ("asset <=", "empty filter value"),
        ("status>=  ", "empty filter value"),
    ],
)
def test_a_bad_comparison_is_still_refused(text: str, message: str) -> None:
    with pytest.raises(QueryParseError, match=message):
        parse_predicate(text)


def test_where_still_splits_on_and_with_any_blanks() -> None:
    preds = parse_where("asset = a  AND\tmodel = b AND  variant = c")
    assert [(p.dimension, p.value) for p in preds] == [
        ("asset", "a"),
        ("model", "b"),
        ("variant", "c"),
    ]
    # "AND" must stand alone between blanks; inside a value it is not a separator.
    assert [p.value for p in parse_where("asset = BRAND")] == ["BRAND"]
