"""The dashboard source and the packaged bundle must not overstate replay or evidence.

``test_public_claims_match_the_code.py`` reads documentation. These surfaces are
read by the same people and were not covered: the dashboard source under
``ui/dashboard/src`` and the built bundle the wheel ships in
``novafabric/serve/static``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SOURCE = _ROOT / "ui" / "dashboard" / "src"
_BUNDLE = _ROOT / "src" / "novafabric" / "serve" / "static"

#: name -> (pattern, a phrasing it exists to catch)
_BANNED: dict[str, tuple[re.Pattern[str], str]] = {
    "every replayed call said to come from a cache": (
        re.compile(r"served\s+from\s+cache|cached\s+(?:model/tool\s+)?responses", re.I),
        "mocked re-executes agent code using cached model/tool responses",
    ),
    "exact and semantic described as re-running and matching": (
        re.compile(r"match\s+by\s+semantics\s+or\s+exact\s+hash", re.I),
        "semantic/exact: match by semantics or exact hash.",
    ),
    "a signature described as proof of what happened": (
        re.compile(r"proof\s+of\s+what\s+happened", re.I),
        "Signed, portable proof of what happened.",
    ),
}


def _files() -> list[Path]:
    source = [p for p in _SOURCE.rglob("*") if p.suffix in {".astro", ".tsx", ".ts"}]
    bundle = [p for p in _BUNDLE.rglob("*") if p.suffix in {".js", ".html"}]
    return source + bundle


def test_both_surfaces_are_found() -> None:
    files = _files()
    assert any(_SOURCE in p.parents for p in files), "no dashboard source found"
    assert any(_BUNDLE in p.parents for p in files), "no packaged bundle found"


@pytest.mark.parametrize("claim", sorted(_BANNED))
def test_each_pattern_catches_the_phrasing_it_exists_for(claim: str) -> None:
    pattern, example = _BANNED[claim]
    assert pattern.search(example), claim


@pytest.mark.parametrize("claim", sorted(_BANNED))
def test_no_ui_surface_makes_the_claim(claim: str) -> None:
    pattern = _BANNED[claim][0]
    hits = [
        str(path.relative_to(_ROOT))
        for path in _files()
        # Prose wraps across source lines, so search the whole file.
        if pattern.search(path.read_text(encoding="utf-8", errors="replace"))
    ]
    assert not hits, f"{claim}: {hits}"
