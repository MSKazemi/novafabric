"""A connector the DSL does not have must not become part of a filter value.

``where`` joins predicates with uppercase ``AND`` only. ``a = x and b = y`` used to
parse as one predicate on the value ``x and b = y``, which matches nothing.
"""

from __future__ import annotations

import pytest

from novafabric.query import QueryParseError
from novafabric.query.parser import parse_predicate, parse_where


@pytest.mark.parametrize(
    "text",
    [
        "status = error and model = gpt-4",
        "status = error And model!=gpt-4",
        "status = error OR status = success",
        "status = error && model = gpt-4",
        "status = error || model = gpt-4",
        "status = 'error' and model = 'gpt-4'",
        "status = error and model IN (a, b)",
        "status IN (error) and tag IN (x)",
    ],
)
def test_an_unsupported_connector_is_refused(text: str) -> None:
    with pytest.raises(QueryParseError, match="uppercase AND"):
        parse_where(text)


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("tag = rock and roll", "rock and roll"),
        ("tag = research or development", "research or development"),
        ("tag = 'x and model = y'", "x and model = y"),
        ("model = gpt-4o", "gpt-4o"),
        ("asset = a=b", "a=b"),
    ],
)
def test_a_value_that_only_looks_similar_still_parses(text: str, value: str) -> None:
    assert parse_predicate(text).value == value


def test_a_quoted_in_value_may_hold_a_connector() -> None:
    assert parse_predicate("tag IN ('x and y = z')").values == ("x and y = z",)
