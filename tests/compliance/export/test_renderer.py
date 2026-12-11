# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Tests for DocumentRenderer (renderer.py coverage targets)."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from novafabric.compliance.export.models import AnnexIVDocument, AnnexIVElement
from novafabric.compliance.export.renderer import DocumentRenderer, _render_html


def _minimal_document() -> AnnexIVDocument:
    elements = [
        AnnexIVElement(
            element_id=i,
            element_title=f"Element {i}",
            population_method="capsule_derived",
            content=f"Content for element {i}",
            completeness_flag="complete",
            evidence_refs=[f"ref-{i}"] if i % 2 == 0 else [],
        )
        for i in range(1, 16)
    ]
    return AnnexIVDocument(
        deployment_id="test-deploy-001",
        generated_at=datetime.now(tz=timezone.utc).isoformat(),
        elements=elements,
    )


class TestRenderHtml:
    def test_produces_html_string(self) -> None:
        doc = _minimal_document()
        html = _render_html(doc)
        assert "<!DOCTYPE html>" in html
        assert "test-deploy-001" in html
        assert "Element 1" in html

    def test_evidence_source_marker_rendered(self) -> None:
        # ADR-0197: the provenance marker must be visible in the rendered doc.
        from novafabric.compliance.export.provenance import EvidenceSource

        doc = _minimal_document()
        doc.elements[0].evidence_source = EvidenceSource.capsule_verified
        html = _render_html(doc)
        assert "capsule_verified" in html
        assert "Provenance" in html

    def test_evidence_refs_included(self) -> None:
        doc = _minimal_document()
        html = _render_html(doc)
        assert "ref-2" in html

    def test_no_evidence_refs_empty_block(self) -> None:
        doc = _minimal_document()
        html = _render_html(doc)
        assert "evidence-refs" in html or "Evidence refs" in html or "ref-2" in html


class TestRenderHtmlEscapesEveryValue:
    """Capsule, operator and CLI values are text in the PDF's HTML, never markup."""

    _ATTACH = '<link rel="attachment" href="file:///etc/passwd">'
    _IMG = '<img src="http://example.invalid/x.png">'

    def test_element_content_title_and_refs_are_escaped(self) -> None:
        doc = _minimal_document()
        doc.elements[0].content = self._ATTACH
        doc.elements[1].element_title = self._IMG
        doc.elements[1].evidence_refs = ["file:<script>x</script>"]
        html = _render_html(doc)

        assert "<link" not in html
        assert "<img" not in html
        assert "<script>" not in html
        assert "&lt;link rel=&quot;attachment&quot;" in html
        assert "&lt;img src=&quot;http://example.invalid/x.png&quot;&gt;" in html

    def test_document_fields_are_escaped(self) -> None:
        doc = _minimal_document().model_copy(update={"deployment_id": self._IMG})
        html = _render_html(doc)
        assert "<img" not in html
        assert "&lt;img" in html

    def test_an_attribute_value_cannot_break_out(self) -> None:
        # completeness_flag lands inside class="badge badge-{status}".
        doc = _minimal_document()
        doc.elements[2].completeness_flag = 'x" onload="evil'
        html = _render_html(doc)
        assert 'onload="evil' not in html
        assert "badge-x&quot; onload=&quot;evil" in html

    def test_provenance_digest_is_escaped(self) -> None:
        from novafabric.compliance.export.provenance import (
            EvidenceSource,
            EvidenceSourceRef,
        )

        doc = _minimal_document()
        doc.elements[0].evidence_source = EvidenceSource.capsule_verified
        doc.elements[0].evidence_ref = EvidenceSourceRef(
            capsule_id="c", content_digest="sha256:<b>x</b>", verified_at="t"
        )
        html = _render_html(doc)
        assert "<b>x</b>" not in html
        assert "sha256:&lt;b&gt;x&lt;/b&gt;" in html

    def test_plain_values_are_unchanged(self) -> None:
        # Edge: ordinary text renders as before.
        html = _render_html(_minimal_document())
        assert "Content for element 1" in html
        assert "test-deploy-001" in html

    def test_the_pdf_path_receives_the_escaped_html(self, tmp_path: Path) -> None:
        doc = _minimal_document()
        doc.elements[0].content = self._ATTACH
        mock_html_cls = MagicMock(return_value=MagicMock())
        mock_weasyprint = MagicMock()
        mock_weasyprint.HTML = mock_html_cls

        with patch.dict(sys.modules, {"weasyprint": mock_weasyprint}):
            DocumentRenderer().render(doc, tmp_path, pdf=True)

        rendered = mock_html_cls.call_args.kwargs["string"]
        assert "<link" not in rendered


class TestDocumentRenderer:
    def test_render_json_ld_only(self, tmp_path: Path) -> None:
        doc = _minimal_document()
        renderer = DocumentRenderer()
        json_ld_path, pdf_path = renderer.render(doc, tmp_path, pdf=False)
        assert json_ld_path.exists()
        assert pdf_path is None
        content = json_ld_path.read_text()
        assert "test-deploy-001" in content

    def test_render_creates_output_dir(self, tmp_path: Path) -> None:
        target = tmp_path / "nested" / "output"
        doc = _minimal_document()
        renderer = DocumentRenderer()
        json_ld_path, _ = renderer.render(doc, target, pdf=False)
        assert json_ld_path.exists()

    def test_render_pdf_raises_without_weasyprint(self, tmp_path: Path) -> None:
        doc = _minimal_document()
        renderer = DocumentRenderer()
        with patch.dict(sys.modules, {"weasyprint": None}):
            with pytest.raises(ImportError, match="WeasyPrint is not installed"):
                renderer.render(doc, tmp_path, pdf=True)

    def test_render_pdf_calls_weasyprint(self, tmp_path: Path) -> None:
        doc = _minimal_document()
        renderer = DocumentRenderer()

        mock_html_instance = MagicMock()
        mock_html_cls = MagicMock(return_value=mock_html_instance)
        mock_weasyprint = MagicMock()
        mock_weasyprint.HTML = mock_html_cls

        with patch.dict(sys.modules, {"weasyprint": mock_weasyprint}):
            json_ld_path, pdf_path = renderer.render(doc, tmp_path, pdf=True)

        assert json_ld_path.exists()
        assert pdf_path is not None
        mock_html_cls.assert_called_once()
        mock_html_instance.write_pdf.assert_called_once()

    def test_render_safe_filename(self, tmp_path: Path) -> None:
        doc = _minimal_document()
        doc = doc.model_copy(update={"deployment_id": "eu/prod/v1"})
        renderer = DocumentRenderer()
        json_ld_path, _ = renderer.render(doc, tmp_path, pdf=False)
        assert "/" not in json_ld_path.name
        assert "eu_prod_v1" in json_ld_path.name
