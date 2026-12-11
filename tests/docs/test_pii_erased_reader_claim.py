"""The CLI reference says who renders an erased PII envelope as ``[erased]``.

Only the Python reader in ``novafabric.pii.envelope`` (``render_value``,
``read_capsule_file``) turns an ``[NFPII:v1:…]`` token into ``[erased]``. No CLI
command, API route or dashboard view calls it, so they show the stored token.
The reference used to say "readers render `[erased]`", which a user reads as
"`nova diff` will show `[erased]`". Each mention of ``[erased]`` must now name
the reader, and the reader must really be unused by the product surfaces (if a
surface starts rendering envelopes, this test fails and the wording is updated).
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CLI_REF = REPO / "docs" / "cli-reference.md"
SRC = REPO / "src" / "novafabric"

_READER_NAMES = re.compile(
    r"\b(render_value|EnvelopeKeyring)\b|pii\.envelope import[^\n]*read_capsule_file"
)


def _paragraphs(text: str) -> list[str]:
    return [p for p in re.split(r"\n\s*\n", text) if p.strip()]


def test_every_erased_mention_names_the_python_reader() -> None:
    mentions = [p for p in _paragraphs(CLI_REF.read_text(encoding="utf-8")) if "`[erased]`" in p]
    assert mentions, "the CLI reference no longer mentions [erased]; update this test"
    for paragraph in mentions:
        assert "novafabric.pii.envelope" in paragraph, paragraph[:200]


def test_old_unqualified_wording_is_gone() -> None:
    text = CLI_REF.read_text(encoding="utf-8")
    assert "(readers render `[erased]`)" not in text
    assert "readers show `[erased]`" not in text


def test_no_product_surface_renders_envelopes() -> None:
    users = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.parent.name != "pii" and _READER_NAMES.search(path.read_text(encoding="utf-8"))
    )
    assert users == [], f"{users} render PII envelopes: update the [erased] wording"
