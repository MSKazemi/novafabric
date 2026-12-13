"""Every ``#heading`` link between two docs pages must point at a heading that exists.

``scripts/check_doc_links.py`` checks the file part of a link and drops the anchor, so a
renamed heading stayed green here and broke the website build, which does check anchors.
The site did not deploy from 2026-11-27 until the two stale links were fixed.
"""

from __future__ import annotations

import re
from pathlib import Path

DOCS = Path(__file__).resolve().parents[2] / "docs"

_LINK = re.compile(r"\]\(([^)\s#]*\.md)?#([^)\s]+)\)")
_FENCE = re.compile(r"^\s*(```|~~~)")


def _prose_lines(text: str) -> list[str]:
    """Lines outside fenced code blocks: a ``#`` comment in a shell block is not a heading."""
    out: list[str] = []
    fence = ""
    for line in text.splitlines():
        mark = _FENCE.match(line)
        if mark and (not fence or mark.group(1) == fence):
            fence = "" if fence else mark.group(1)
        elif not fence:
            out.append(line)
    return out


def _slug(heading: str) -> str:
    """GitHub's heading anchor: visible text, lower case, punctuation dropped, spaces to '-'."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    # Raw HTML is markup; ``\\<cmd\\>`` and ``<cmd>`` in a code span are visible text and stay.
    spans = text.split("`")
    spans[::2] = [re.sub(r"(?<!\\)<[^>]+(?<!\\)>", "", span) for span in spans[::2]]
    text = "".join(spans).replace("*", "")
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    anchors: set[str] = set()
    seen: dict[str, int] = {}
    for line in _prose_lines(path.read_text(encoding="utf-8")):
        anchors.update(re.findall(r"<a\s+(?:id|name)=\"([^\"]+)\"", line))
        heading = re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", line)
        if not heading:
            continue
        slug = _slug(heading.group(1))
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchors.add(f"{slug}-{count}" if count else slug)
    return anchors


def test_every_anchor_between_docs_pages_resolves() -> None:
    broken: list[str] = []
    checked = 0
    for page in sorted(DOCS.rglob("*.md")):
        for line in _prose_lines(page.read_text(encoding="utf-8")):
            for target, anchor in _LINK.findall(line):
                if "://" in target:
                    continue
                dest = (page.parent / target).resolve() if target else page
                if not dest.is_file():
                    continue  # the file part is check_doc_links.py's job
                checked += 1
                if anchor not in _anchors(dest):
                    broken.append(f"{page.relative_to(DOCS)} -> {target or ''}#{anchor}")
    assert checked > 0, "no anchor links found: the pattern is broken"
    assert not broken, "stale heading anchors:\n  " + "\n  ".join(broken)
