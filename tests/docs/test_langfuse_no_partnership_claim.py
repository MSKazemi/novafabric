"""No public page claims that Langfuse is a partner of NovaFabric or stands behind it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_TUTORIAL = _ROOT / "docs/tutorials/use-novafabric-with-langfuse.md"
_DISCLAIMER = "This is not an official Langfuse integration, and Langfuse does not endorse it."

_PAGES = [
    _ROOT / "README.md",
    *sorted((_ROOT / "docs").rglob("*.md")),
    *sorted((_ROOT / "integrations/langfuse").rglob("*.md")),
    *sorted((_ROOT / "examples").glob("langfuse-*/*.md")),
]

#: A claim that Langfuse takes part: a partnership, an endorsement, an official or certified
#: integration. A sentence that denies one is taken out before the search.
_CLAIM = re.compile(
    r"official(?:ly)?[\w ,-]{0,40}langfuse"
    r"|langfuse[\w ,-]{0,40}(?:official(?:ly)?|partner(?:ship|ed|s)?\b|endors\w+|certif\w+)"
    r"|(?:partner(?:ship|ed)? with|endorsed by|certified by)[\w ,-]{0,20}langfuse",
    re.IGNORECASE,
)
_DENIAL = re.compile(re.escape(_DISCLAIMER), re.IGNORECASE)


def _claims(text: str) -> list[str]:
    return _CLAIM.findall(_DENIAL.sub("", " ".join(text.split())))


def test_the_tutorial_says_that_it_is_not_an_official_integration() -> None:
    assert _DISCLAIMER in " ".join(_TUTORIAL.read_text(encoding="utf-8").split())


@pytest.mark.parametrize("page", _PAGES, ids=lambda p: p.relative_to(_ROOT).as_posix())
def test_no_page_claims_a_partnership_with_langfuse(page: Path) -> None:
    assert _claims(page.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    "claim",
    [
        "The official Langfuse integration.",
        "NovaFabric is a Langfuse partner.",
        "Built in partnership with Langfuse.",
        "An integration endorsed by Langfuse.",
        "Langfuse has certified this exporter.",
    ],
)
def test_the_search_finds_a_claim(claim: str) -> None:
    assert _claims(claim)
