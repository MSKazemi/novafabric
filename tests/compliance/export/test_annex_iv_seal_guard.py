# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Annex IV: ``capsule_verified`` only when the seal guard passes (owner decision A52).

A present ``.seal`` that fails verification demotes every ``capsule_verified`` element
to ``unverifiable`` (no ref); the document is still built. A never-sealed capsule keeps
today's labels. Operator-asserted elements are untouched either way.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.compliance.export import _seal_guard
from novafabric.compliance.export.annex_iv import AnnexIVExporter
from novafabric.compliance.export.models import AnnexIVDocument
from novafabric.compliance.export.provenance import EvidenceSource, validate_marked
from novafabric.trust.novaseal.capsule_verify import SealVerdict


def _sources(doc: AnnexIVDocument) -> list[EvidenceSource | None]:
    return [e.evidence_source for e in doc.elements]


def test_an_unsealed_capsule_keeps_capsule_verified(minimal_capsule_dir: Path) -> None:
    doc = AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)
    assert EvidenceSource.capsule_verified in _sources(doc)


def test_a_broken_seal_leaves_no_element_capsule_verified(minimal_capsule_dir: Path) -> None:
    baseline = AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)
    verified_ids = {
        e.element_id
        for e in baseline.elements
        if e.evidence_source is EvidenceSource.capsule_verified
    }
    assert verified_ids  # the fixture must exercise the demotion

    (minimal_capsule_dir / ".seal").write_text("not a seal directory")  # present, fails
    doc = AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)

    by_id = {e.element_id: e for e in doc.elements}
    for elem_id in verified_ids:
        assert by_id[elem_id].evidence_source is EvidenceSource.unverifiable, elem_id
        assert by_id[elem_id].evidence_ref is None, elem_id
    assert EvidenceSource.capsule_verified not in _sources(doc)
    assert (doc.seal_status, doc.seal_reason) == ("invalid", "seal_not_a_directory")
    validate_marked(doc.completeness_summary())


def test_operator_elements_keep_their_label_under_a_broken_seal(
    minimal_capsule_dir: Path,
) -> None:
    baseline = AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)
    (minimal_capsule_dir / ".seal").write_text("x")
    doc = AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)
    for before, after in zip(baseline.elements, doc.elements, strict=True):
        if before.evidence_source is not EvidenceSource.capsule_verified:
            assert after.evidence_source is before.evidence_source, before.element_id


def test_the_seal_guard_reason_is_what_is_reported(
    minimal_capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _broken(capsule_dir: Path, must_cover: object = ()) -> SealVerdict:
        return SealVerdict("invalid", "evidence_edited")

    (minimal_capsule_dir / ".seal").mkdir()
    monkeypatch.setattr(_seal_guard, "_verdict", _broken)
    doc = AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)
    assert EvidenceSource.capsule_verified not in _sources(doc)
    assert (doc.seal_status, doc.seal_reason) == ("invalid", "evidence_edited")
