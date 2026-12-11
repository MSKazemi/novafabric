"""Every public citation surface names both papers, and the same one as primary."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PAPER = "2609.12582"
REPORT = "2610.34594"
REPORT_TITLE = (
    "NovaFabric: A Black-Box Recorder for AI Agents with Sealed, Replayable, "
    "Diffable and Auditable Runs"
)
SURFACES = ("README.md", "llms.txt", "docs/for-researchers.md")


def _citation() -> dict:
    return yaml.safe_load((REPO_ROOT / "CITATION.cff").read_text(encoding="utf-8"))


@pytest.mark.parametrize("rel", SURFACES)
def test_surface_names_both_papers_and_labels_the_report(rel: str) -> None:
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    assert f"https://arxiv.org/abs/{PAPER}" in text
    assert f"https://arxiv.org/abs/{REPORT}" in text
    assert REPORT_TITLE in text
    flat = " ".join(text.split()).lower()
    assert "companion technical report" in flat
    assert "no new experiments" in flat


def test_citation_file_keeps_the_research_paper_preferred() -> None:
    preferred = _citation()["preferred-citation"]
    assert preferred["url"] == f"https://arxiv.org/abs/{PAPER}"


def test_citation_file_lists_the_report_as_a_reference() -> None:
    (report,) = [
        ref
        for ref in _citation()["references"]
        if ref["url"] == f"https://arxiv.org/abs/{REPORT}"
    ]
    assert report["title"] == REPORT_TITLE
    assert report["identifiers"][0]["value"] == f"arXiv:{REPORT}"
    assert "no new experiments" in report["notes"]
