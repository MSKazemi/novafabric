# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Annex IV: ``capsule_verified`` only when the seal guard passes.

A present ``.seal`` that fails verification refuses the export, as every export does.
A never-sealed capsule keeps its labels. The builder's own demotion to
``unverifiable`` remains for a seal that stops verifying after the export gate.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from novafabric.compliance.export import annex_iv
from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError
from novafabric.compliance.export.annex_iv import AnnexIVExporter
from novafabric.compliance.export.models import AnnexIVDocument
from novafabric.compliance.export.provenance import EvidenceSource


def _sources(doc: AnnexIVDocument) -> list[EvidenceSource | None]:
    return [e.evidence_source for e in doc.elements]


def test_an_unsealed_capsule_keeps_capsule_verified(minimal_capsule_dir: Path) -> None:
    doc = AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)
    assert EvidenceSource.capsule_verified in _sources(doc)


def test_a_broken_seal_refuses_the_export(minimal_capsule_dir: Path) -> None:
    (minimal_capsule_dir / ".seal").write_text("not a seal directory")  # present, fails

    with pytest.raises(CapsuleSealInvalidError, match="seal_not_a_directory"):
        AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)


def test_the_seal_guard_reason_is_what_is_reported(
    minimal_capsule_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def _broken(capsule_dir: Path) -> bool:
        raise CapsuleSealInvalidError(capsule_dir, "evidence_edited")

    monkeypatch.setattr(annex_iv, "seal_is_valid_or_refuse", _broken)
    with caplog.at_level(logging.WARNING, logger=annex_iv.__name__):
        doc = AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)
    assert EvidenceSource.capsule_verified not in _sources(doc)
    assert "reason=evidence_edited" in caplog.text
