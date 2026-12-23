"""``IN`` list items: a comma inside quotes belongs to the value."""

from __future__ import annotations

import pytest

from novafabric.query.errors import QueryParseError
from novafabric.query.parser import parse_predicate


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("asset IN ('a,b', c)", ("a,b", "c")),
        ('asset IN (c, "a,b")', ("c", "a,b")),
        ("asset IN (O'Brien, b)", ("O'Brien", "b")),
        ("asset IN (a,, b,)", ("a", "b")),
        ("""asset IN ("it's,here")""", ("it's,here",)),
    ],
)
def test_in_values(text: str, values: tuple[str, ...]) -> None:
    predicate = parse_predicate(text)
    assert predicate.values == values
    # The normalized text (saved views, the echoed query) means the same thing.
    assert parse_predicate(predicate.normalized()).values == values


def test_empty_in_list_is_still_refused() -> None:
    with pytest.raises(QueryParseError):
        parse_predicate("asset IN ( , )")
