"""docs/novaseal-stability.md must state the cap-001 mode the PII gate actually runs in."""

from __future__ import annotations

from pathlib import Path

from novafabric.compliance.pii import gate

_DOC = Path(__file__).resolve().parents[2] / "docs" / "novaseal-stability.md"


def _cap001_text() -> str:
    lines = _DOC.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if "OQ-01" in line or "legal-hold" in line)


def test_the_doc_does_not_call_oq01_unresolved_while_the_gate_is_active() -> None:
    text = _cap001_text()
    assert text, "the cap-001 rows must still mention OQ-01"
    assert ("unresolved" in text.lower()) is gate._OQ01_UNRESOLVED
    assert ("pending OQ-01" in text) is gate._OQ01_UNRESOLVED


def test_the_doc_names_the_resolving_adr() -> None:
    if gate._OQ01_UNRESOLVED:  # pragma: no cover - only after a deliberate revert
        return
    assert "ADR-0069" in _DOC.read_text(encoding="utf-8")


def test_the_surfaces_stay_experimental() -> None:
    # Edge: the wording fix does not promote anything.
    row = next(
        line
        for line in _DOC.read_text(encoding="utf-8").splitlines()
        if line.startswith("| Cap-001: `RedactionManifest` schema")
    )
    assert "**Experimental**" in row
