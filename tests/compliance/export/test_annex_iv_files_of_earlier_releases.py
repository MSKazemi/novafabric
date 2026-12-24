"""Annex IV files that earlier releases wrote still read and verify.

Elements 10 to 15 were called points of Annex IV, which has nine. Their wording changed;
their ids did not. A user holds documents and safety cases with the old wording, so the
files here were written by the old code itself (see the README beside them).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance.export.annex_iv import _capsule_ref
from novafabric.compliance.export.models import AnnexIVDocument
from novafabric.compliance.export.renderer import _render_html
from novafabric.safetycase.models import SafetyCase
from novafabric.safetycase.templates import iter_claims, load_template

jsonschema = pytest.importorskip("jsonschema")

_ROOT = Path(__file__).resolve().parents[3]
_FILES = _ROOT / "tests/fixtures/annex-iv/made-by-release"
_CAPSULE = _ROOT / "tests/fixtures/golden-capsule/v0.109.0-evidence-lab/corrected"
_SCHEMA = _ROOT / "src/novafabric/schemas/annex-iv-document.schema.json"

runner = CliRunner()
releases = pytest.mark.parametrize("release", ["v0.57.0", "v0.122.0"])


def _document(release: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((_FILES / f"{release}-annex-iv.jsonld").read_text())
    return loaded


def _case(release: str) -> Path:
    return _FILES / f"{release}-safety-case.json"


@releases
def test_the_files_have_the_old_wording(release: str) -> None:
    """Otherwise the tests below would check files of today."""
    titles = {e["element_id"]: e["element_title"] for e in _document(release)["elements"]}
    assert titles[11] == "Description of the human oversight measures"
    assert "Annex IV(11): human-oversight measures." in _case(release).read_text()


@releases
def test_a_document_is_valid_and_reads_back_unchanged(release: str) -> None:
    raw = _document(release)
    jsonschema.validate(raw, json.loads(_SCHEMA.read_text()))
    document = AnnexIVDocument.model_validate(raw)
    assert [e.element_id for e in document.elements] == list(range(1, 16))
    again = document.model_dump(by_alias=True, mode="json")
    for old, new in zip(raw["elements"], again["elements"], strict=True):
        assert {key: new[key] for key in old} == old
    assert {k: again[k] for k in raw if k != "elements"} == {
        k: v for k, v in raw.items() if k != "elements"
    }


def test_the_capsule_digest_in_an_old_document_can_be_computed_again() -> None:
    """v0.57.0 wrote no evidence reference, so only the later document has one."""
    stored = {
        e["evidence_ref"]["content_digest"]
        for e in _document("v0.122.0")["elements"]
        if e.get("evidence_ref")
    }
    now = _capsule_ref(_CAPSULE, "2026-12-24T00:00:00Z")
    assert now is not None
    assert stored == {now.content_digest}


@releases
def test_a_document_still_renders(release: str) -> None:
    page = _render_html(AnnexIVDocument.model_validate(_document(release)))
    assert "Description of the human oversight measures" in page
    assert "has 9 points" in page  # the page corrects what the old titles suggest


@releases
def test_a_safety_case_verifies_against_its_capsule(release: str) -> None:
    result = runner.invoke(
        app, ["safety-case", "verify", str(_case(release)), "--capsule", str(_CAPSULE)]
    )
    assert result.exit_code == 0, result.output
    assert "safety case OK" in result.output


@releases
def test_a_changed_claim_of_an_old_case_is_still_found(release: str, tmp_path: Path) -> None:
    text = _case(release).read_text()
    changed = tmp_path / "case.json"
    changed.write_text(text.replace("human-oversight measures.", "human-oversight measures, met."))
    assert changed.read_text() != text
    result = runner.invoke(app, ["safety-case", "verify", str(changed), "--capsule", str(_CAPSULE)])
    assert result.exit_code == 3, result.output


@releases
def test_the_template_still_knows_every_claim_of_an_old_case(release: str) -> None:
    """The verifier takes a claim's children from today's template, by claim id."""
    case = SafetyCase.model_validate_json(_case(release).read_text())
    known = {c.id for c in iter_claims(load_template(case.template_id))}
    stored = {n.id for n in case.nodes if n.node_type == "claim"}
    assert stored == known


@releases
@pytest.mark.parametrize("fmt", ["json", "markdown", "annex-iv", "nist-rmf"])
def test_an_old_case_exports_with_its_own_words(release: str, fmt: str) -> None:
    result = runner.invoke(app, ["safety-case", "export", str(_case(release)), "--format", fmt])
    assert result.exit_code == 0, result.output
    assert "Annex IV(11): human-oversight measures." in result.output
    if fmt == "annex-iv":
        assert "numbered by NovaFabric, not the points of Annex IV" in result.output
