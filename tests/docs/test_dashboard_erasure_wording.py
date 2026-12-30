"""The dashboard guide quotes the erasure heading as the console writes it."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_quoted_erasure_heading_is_the_console_s() -> None:
    guide = " ".join((ROOT / "docs" / "dashboard.md").read_text(encoding="utf-8").split())
    notice = (
        ROOT / "ui" / "dashboard" / "src" / "components" / "ui" / "NotErasedNotice.tsx"
    ).read_text(encoding="utf-8")

    quoted = re.findall(r"\*(Erasure may be [a-z]+)\*", guide)

    assert quoted
    assert [text for text in quoted if f"'{text}.'" not in notice] == []
