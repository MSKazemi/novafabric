"""The `nova erasure` stub docs point at paths that exist (ADR-0210).

The CLI text was corrected to stop naming a `POST /v0/erasure` route (ADR-0210
D7 only plans one) and a "cap-003 gate", but the cli-reference section kept
recommending both as the working path.
"""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_REFERENCE = REPO_ROOT / "docs" / "cli-reference.md"


def _section(start: str, end: str) -> str:
    text = CLI_REFERENCE.read_text(encoding="utf-8")
    begin = text.index(start)
    stop = text.index(end, begin + len(start))  # the next heading, not *start* itself
    return " ".join(text[begin:stop].split())


def test_request_section_does_not_recommend_the_planned_v0_route() -> None:
    section = _section("### nova erasure request", "### nova erasure status")
    assert "or `POST /v0/erasure` on the server" not in section
    assert "fail-closed cap-003 gate" not in section
    assert "`POST /api/compliance/erasure/request`" in section
    assert "is **planned** (ADR-0210 D7), not implemented" in section


def test_status_section_names_where_queued_requests_are_listed() -> None:
    section = _section("### nova erasure status", "### ")
    assert "`nova pii erasure-queue list` (experimental)" in section
