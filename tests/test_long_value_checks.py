"""A long value is checked without a step of Python code for each of its characters.

A request chooses the length of an id, a name and of what a recorded command line quotes.
The tests count how often a character is looked up, not time.
"""

from __future__ import annotations

import unicodedata

import pytest

from novafabric._command_line import quote
from novafabric._names import name_problem
from novafabric._safe_path import MAX_SEGMENT_BYTES, is_safe_path_segment, require_path_segment

LONG = 200_000
#: A long name that is still within the length a name may have.
SHORT = 1_000


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The characters that are looked up in the Unicode database."""
    seen: list[str] = []
    category = unicodedata.category

    def counting(ch: str) -> str:
        seen.append(ch)
        return category(ch)

    monkeypatch.setattr(unicodedata, "category", counting)
    return seen


@pytest.mark.parametrize(
    "value", ["x" * LONG, "é" * LONG, "x" * LONG + "/.."], ids=["plain", "two-byte", "traversal"]
)
def test_a_long_id_is_refused_by_its_length(value: str, lookups: list[str]) -> None:
    assert not is_safe_path_segment(value)
    with pytest.raises(ValueError, match=f"longer than {MAX_SEGMENT_BYTES} bytes"):
        require_path_segment(value, "run_id")
    assert len(lookups) == 0


@pytest.mark.parametrize(
    ("word", "shown"),
    [
        ("x" * LONG, "x" * LONG),
        ("a b" * LONG, "'" + "a b" * LONG + "'"),
        ("ab\n" * LONG, "$'" + "ab\\n" * LONG + "'"),
        ("it's\u202e!" * LONG, "$'" + "it\\047s\\342\\200\\256\\041" * LONG + "'"),
    ],
    ids=["plain", "spaces", "newlines", "unseen"],
)
def test_a_long_word_is_quoted_by_its_distinct_characters(
    word: str, shown: str, lookups: list[str]
) -> None:
    assert quote(word) == shown
    assert len(lookups) <= 3 * len(set(word))


@pytest.mark.parametrize(
    ("name", "problem"),
    [
        ("x" * SHORT, None),
        (" " * SHORT, "must not be blank"),
        (" " * SHORT + "x", None),
        ("x" * SHORT + "\n", "control character"),
        ("x" * SHORT + "\u00a0", "space other than the ASCII one"),
    ],
    ids=["plain", "blank", "leading-blanks", "newline", "no-break-space"],
)
def test_a_long_name_is_checked_by_its_distinct_characters(
    name: str, problem: str | None, lookups: list[str]
) -> None:
    found = name_problem(name)
    assert found is None if problem is None else found is not None and problem in found
    assert len(lookups) <= 3 * len(set(name))


@pytest.mark.parametrize(
    "name", ["x" * 1_025, "a" + "\u200d" * LONG, " " * LONG], ids=["plain", "joiners", "blank"]
)
def test_an_over_long_name_is_refused_before_its_characters(
    name: str, lookups: list[str]
) -> None:
    assert name_problem(name) == "must be at most 1,024 characters"
    assert lookups == []


def test_the_longest_name_that_is_taken(lookups: list[str]) -> None:
    assert name_problem("x" * 1_024) is None
