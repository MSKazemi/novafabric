"""docs/standards-evidence-matrix.md names the negative tests behind its rows: they exist."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "docs" / "standards-evidence-matrix.md"
_CITED = re.compile(r"`(tests/[\w/]+\.py)::(test_\w+)`")


def _section() -> str:
    text = PAGE.read_text(encoding="utf-8")
    start = text.index("## What the negative tests show")
    return text[start:text.index("\n## ", start + 3)]


def test_every_row_of_the_matrix_has_a_line() -> None:
    rows = {line.split("|")[1].strip() for line in _section().splitlines() if line.startswith("| ")}
    assert {"1", "2", "3", "4", "5", "6", "7", "8a", "8b", "9", "10"} <= rows


def test_every_named_test_exists() -> None:
    cited = _CITED.findall(_section())
    assert len(cited) >= 20
    missing = [
        f"{path}::{name}"
        for path, name in cited
        if not (ROOT / path).is_file()
        or f"def {name}(" not in (ROOT / path).read_text(encoding="utf-8")
    ]
    assert missing == []
