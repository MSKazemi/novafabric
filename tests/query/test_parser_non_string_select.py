"""A ``select`` that is not text is a parse error, not an ``AttributeError``."""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.query.parser import QueryParseError, parse_select


@pytest.mark.parametrize(
    "value",
    [[1], ["count(runs)", None], [["count(runs)"]], 5, None, {"a": 1}],
    ids=["number", "null-item", "nested", "bare-number", "bare-null", "mapping"],
)
def test_non_string_select_is_a_parse_error(value: Any) -> None:
    with pytest.raises(QueryParseError, match="select"):
        parse_select(value)
