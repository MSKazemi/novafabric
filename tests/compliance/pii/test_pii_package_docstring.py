# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""The cap-001 package docstring must state the mode the gate actually runs in."""

from __future__ import annotations

import novafabric.compliance.pii as pii
from novafabric.compliance.pii import gate
from novafabric.compliance.pii.manifest import RedactionManifest


def test_the_package_docstring_matches_the_gate_mode() -> None:
    doc = pii.__doc__ or ""
    # The gate's own switch decides legal-hold staging; the docstring must agree.
    assert ("LEGAL-HOLD DRAFT MODE until" in doc) is gate._OQ01_UNRESOLVED
    assert ("UNRESOLVED" in doc) is gate._OQ01_UNRESOLVED


def test_active_mode_is_described_when_the_gate_is_active() -> None:
    if gate._OQ01_UNRESOLVED:  # pragma: no cover - only after a deliberate revert
        return
    doc = pii.__doc__ or ""
    assert "ACTIVE" in doc
    assert "ADR-0069" in doc
    assert "legal_hold_mode=False" in doc


def test_the_compliance_package_docstring_agrees() -> None:
    import novafabric.compliance as compliance

    doc = compliance.__doc__ or ""
    assert ("UNRESOLVED" in doc) is gate._OQ01_UNRESOLVED
    assert ("LEGAL-HOLD DRAFT MODE" in doc) is gate._OQ01_UNRESOLVED


def test_a_new_manifest_defaults_to_not_legal_hold() -> None:
    # Edge: the manifest default the docstring names.
    assert RedactionManifest(capsule_id="c").legal_hold_mode is False
