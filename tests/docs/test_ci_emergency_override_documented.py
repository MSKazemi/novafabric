"""``docs/ci.md`` must keep the emergency-override procedure and the publishing statement.

The page documents how the ``main`` ruleset may be overridden in an emergency (who, how it is
recorded, how it is restored, that ``bypass_actors`` stays empty) and where releases are built
and published. Losing either section, or the names that make them checkable, fails here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[2] / "docs" / "ci.md"

OVERRIDE = "Emergency override of the main ruleset"
RELEASES = "Where releases are built and published"
PUBLISHING_SENTENCE = (
    "Releases are built and published only by this repository's workflows, and mirrors do not run release "
    "workflows"
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _section(text: str, heading: str) -> str:
    """Body of the ``## heading`` section, up to the next ``## `` heading."""
    match = re.search(rf"^## {re.escape(heading)}\s*$", text, flags=re.MULTILINE)
    assert match, f"docs/ci.md has no '## {heading}' heading"
    rest = text[match.end() :]
    nxt = re.search(r"^## ", rest, flags=re.MULTILINE)
    return rest[: nxt.start()] if nxt else rest


@pytest.fixture(name="text")
def _text() -> str:
    return PAGE.read_text(encoding="utf-8")


def test_override_section_names_bypass_actors_and_ci_ok(text: str) -> None:
    body = _flat(_section(text, OVERRIDE))
    assert "`bypass_actors`" in body
    assert "`ci-ok`" in body
    assert "temporary edit of the ruleset itself" in body


def test_override_section_covers_who_record_and_restore(text: str) -> None:
    body = _flat(_section(text, OVERRIDE))
    for needle in ("administrator", "recorded", "restore", "throwaway branch"):
        assert needle in body, needle


def test_release_section_states_where_releases_are_published(text: str) -> None:
    body = _flat(_section(text, RELEASES))
    assert PUBLISHING_SENTENCE in body


def test_the_page_names_the_three_load_bearing_terms(text: str) -> None:
    flat = _flat(text)
    for needle in ("bypass_actors", "ci-ok", PUBLISHING_SENTENCE):
        assert needle in flat, needle


@pytest.mark.parametrize("heading", [OVERRIDE, RELEASES])
def test_the_guard_fails_when_a_heading_is_renamed(text: str, heading: str) -> None:
    """Mutation proof: a copy of the page with the heading renamed is refused."""
    mutated = text.replace(f"## {heading}", f"## {heading} (renamed)")
    assert mutated != text
    with pytest.raises(AssertionError, match="has no '## "):
        _section(mutated, heading)
