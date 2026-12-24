"""Annex IV of the EU AI Act has nine points; our 15 elements are our own checklist.

The product called them "15 mandatory elements" and cited points 10 to 15, which do not
exist. Read in Regulation (EU) 2024/1689 and its consolidated version of 27 July 2026.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from novafabric.compliance.export.annex_iv import AnnexIVExporter
from novafabric.compliance.export.models import ANNEX_IV_CHECKLIST_NOTE
from novafabric.compliance.export.renderer import _render_html
from novafabric.safetycase.templates import iter_leaf_claims, load_template

_ROOT = Path(__file__).resolve().parents[3]
_POINTS = 9

#: "Annex IV(2)(e) and (3)", "Annex IV point 2(e) and 3", "Annex IV elements 3-5", "Annex IV §11".
_ONE = r"\(?\d+\)?(?:\([a-z]+\))*"
_CITATION = re.compile(
    rf"Annex[ -]IV\s*(?:§\s*|(?:points?|items?|elements?|sections?)\s+|(?=\(\d))"
    rf"({_ONE}(?:\s*(?:,|and|or|to|-|–)\s*{_ONE})*)"
)
_AS_LAW = re.compile(
    r"\b(?:15|fifteen)\s+(?:mandatory|required|EU AI Act|Annex[ -]IV)\b", re.IGNORECASE
)

#: Its description still has the old words. A published schema changes only by decision.
_SCHEMA = "src/novafabric/schemas/annex-iv-document.schema.json"


def _bad_citations(text: str) -> list[str]:
    flat = re.sub(r"\s*\n[\s#*]*", " ", text)
    found = [
        m.group(0)
        for m in _CITATION.finditer(flat)
        if any(int(n) > _POINTS for n in re.findall(r"\d+", m.group(1)))
    ]
    return found + [m.group(0) for m in _AS_LAW.finditer(flat)]


@pytest.mark.parametrize(
    "text",
    [
        "Annex IV(10): intended purpose",
        "Annex IV §11 (human oversight)",
        "Annex IV item 13",
        "Annex IV elements 3-15",
        "Annex IV(2)(e) and (12)",
        "the 15 mandatory\n    elements",
        "all 15 Annex IV elements",
        "the same 15 EU AI Act Annex IV element ids",
    ],
)
def test_the_scan_finds_a_wrong_text(text: str) -> None:
    assert _bad_citations(text)


@pytest.mark.parametrize(
    "text",
    ["Annex IV(2)(e) and (3), Art. 14", "Annex IV(9)", "Annex IV(1)(a), Art. 9(2)(b)",
     "15 elements for the 9 points of Annex IV", "Annex IV point 3. Art. 15"],
)
def test_the_scan_accepts_a_right_text(text: str) -> None:
    assert _bad_citations(text) == []


def _current_texts() -> list[Path]:
    files = [_ROOT / "README.md", _ROOT / "ROADMAP.md"]
    for folder, suffixes in (
        ("src/novafabric", {".py", ".yaml", ".json"}),
        ("docs", {".md"}),
        ("ui/dashboard/src", {".ts", ".tsx"}),
    ):
        files += [p for p in (_ROOT / folder).rglob("*") if p.suffix in suffixes and p.is_file()]
    skip = (_ROOT / "docs" / "releases", _ROOT / "src" / "novafabric" / "serve" / "static")
    return [
        p for p in files if p != _ROOT / _SCHEMA and not any(s in p.parents for s in skip)
    ]


def test_no_current_text_cites_a_point_above_nine() -> None:
    bad = {}
    for path in _current_texts():
        text = path.read_text(encoding="utf-8", errors="replace")
        if ("Annex" in text or "15 mandatory" in text) and (found := _bad_citations(text)):
            bad[str(path.relative_to(_ROOT))] = found
    assert bad == {}


def test_elements_10_to_15_are_called_our_own() -> None:
    mapping = _ROOT / "src/novafabric/compliance/export/annex_iv_mapping.yaml"
    titles = {
        e["element_id"]: e["element_title"]
        for e in yaml.safe_load(mapping.read_text(encoding="utf-8"))["elements"]
    }
    statements = {
        int(c.id.rsplit("-", 1)[1]): c.statement
        for c in iter_leaf_claims(load_template("eu-ai-act-annex-iv-v0"))
    }
    assert sorted(titles) == sorted(statements) == list(range(1, 16))
    for n in range(1, _POINTS + 1):
        assert "NovaFabric" not in titles[n]
        assert statements[n].startswith(f"Annex IV({n}):")
    for n in range(_POINTS + 1, 16):
        assert "NovaFabric item" in titles[n]
        assert statements[n].startswith(f"NovaFabric item {n}:")
        cited = re.compile(r"Annex IV\(.*|Art\. .*|a run record .*")
        assert cited.search(titles[n]), titles[n]
        assert cited.search(titles[n]).group(0).rstrip(")") == (  # type: ignore[union-attr]
            cited.search(statements[n]).group(0).rstrip(").")  # type: ignore[union-attr]
        )


def test_the_pdf_page_says_what_the_elements_are(minimal_capsule_dir: Path) -> None:
    page = _render_html(AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir))
    assert "own checklist" in page and "has 9 points" in page
    assert "§1" not in page
    assert "not that a point of Annex IV is met" in ANNEX_IV_CHECKLIST_NOTE
