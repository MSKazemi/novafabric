# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Tests for GDPR Art.30 RoPA exporter (cap-007)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml


@pytest.fixture()
def capsule_dir(tmp_path: Path) -> Path:
    d = tmp_path / "cap-ropa-001"
    d.mkdir()
    manifest = {
        "schema_version": "1.0.0",
        "run_id": "run-ropa-001",
        "asset_id": "asset-ropa-001",
        "status": "production",
        "capture_level": "standard",
        "model": "gpt-4o",
        "provider": "openai",
    }
    with open(d / "capsule.yaml", "w") as f:
        yaml.dump(manifest, f)
    return d


@pytest.fixture()
def capsule_dir_with_redaction(capsule_dir: Path) -> Path:
    redaction = {
        "total_detections": 10,
        "redacted_count": 10,
        "redacted_items": [
            {"pii_type": "EMAIL", "redacted": True},
            {"pii_type": "PHONE", "redacted": True},
        ],
    }
    (capsule_dir / "redaction_manifest.json").write_text(json.dumps(redaction))
    return capsule_dir


class TestGDPRRoPAExporter:
    def test_build_ropa_entry_minimal(self, capsule_dir: Path) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        exporter = GDPRRoPAExporter()
        entry = exporter.build_ropa_entry(capsule_dir)

        assert entry.run_id == "run-ropa-001"
        assert entry.asset_id == "asset-ropa-001"
        assert entry.completeness == "partial"
        assert "controller_name" in entry.missing_fields
        assert "controller_contact" in entry.missing_fields

    def test_build_ropa_entry_with_operator_config(
        self, capsule_dir_with_redaction: Path
    ) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        exporter = GDPRRoPAExporter(
            operator_config={
                "controller_name": "Acme Corp",
                "controller_contact": "dpo@acme.com",
                "processing_purposes": ["support"],
                "legal_basis": "contract",
                "data_subject_categories": ["customers"],
                "personal_data_categories": ["contact details"],
            }
        )
        entry = exporter.build_ropa_entry(capsule_dir_with_redaction)

        assert entry.controller_name == "Acme Corp"
        assert entry.controller_contact == "dpo@acme.com"
        assert entry.completeness == "complete"
        assert entry.missing_fields == []

        # A declared list does not depend on there being a PII record.
        (capsule_dir_with_redaction / "redaction_manifest.json").unlink()
        unexamined = exporter.build_ropa_entry(capsule_dir_with_redaction)
        assert unexamined.completeness == "complete"
        assert unexamined.personal_data_categories == ["contact details"]
        assert unexamined.detected_personal_data_categories == []

    def test_an_unsealed_capsule_claims_no_signing(self, capsule_dir: Path) -> None:
        """Review compliance-privacy-12: DSSE signing was listed for every capsule."""
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        entry = GDPRRoPAExporter().build_ropa_entry(capsule_dir)
        assert "dsse_envelope_signing" not in entry.security_measures

    def test_a_file_named_evidence_bundle_is_no_integrity_measure(
        self, capsule_dir: Path
    ) -> None:
        """An empty ``{}`` named evidence_bundle.json listed an Art.30(1)(g) integrity
        measure: nothing writes that file into a capsule, and nothing checked it."""
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        (capsule_dir / "evidence_bundle.json").write_text("{}")
        entry = GDPRRoPAExporter().build_ropa_entry(capsule_dir)
        assert entry.security_measures == []

    def test_a_directory_named_evidence_bundle_is_no_integrity_measure(
        self, capsule_dir: Path
    ) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        (capsule_dir / "evidence_bundle.json").mkdir()
        entry = GDPRRoPAExporter().build_ropa_entry(capsule_dir)
        assert "evidence_bundle_integrity" not in entry.security_measures

    def test_a_verifying_seal_is_the_only_listed_measure(
        self, capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.compliance.export import gdpr_ropa

        (capsule_dir / "evidence_bundle.json").write_text("{}")
        monkeypatch.setattr(gdpr_ropa, "seal_is_valid_or_refuse", lambda _d: True)
        entry = gdpr_ropa.GDPRRoPAExporter().build_ropa_entry(capsule_dir)
        assert entry.security_measures == ["dsse_envelope_signing"]

    def test_personal_data_categories_from_redaction(
        self, capsule_dir_with_redaction: Path
    ) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        entry = GDPRRoPAExporter().build_ropa_entry(capsule_dir_with_redaction)
        assert "email" in entry.personal_data_categories
        assert "phone" in entry.personal_data_categories

    def test_a_detected_list_is_marked_detected_only_and_unconfirmed(
        self, capsule_dir_with_redaction: Path, tmp_path: Path
    ) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        exporter = GDPRRoPAExporter(
            operator_config={
                "controller_name": "Acme",
                "controller_contact": "dpo@acme.com",
                "processing_purposes": ["support"],
                "legal_basis": "contract",
                "data_subject_categories": ["customers"],
            }
        )
        document = exporter.build_ropa_document([capsule_dir_with_redaction])
        entry = document.entries[0]
        assert entry.personal_data_categories == ["email", "phone"]
        assert entry.personal_data_categories_source == "detected_only"
        assert entry.missing_fields == ["personal_data_categories"]
        assert entry.completeness == "partial"

        out = tmp_path / "ropa.jsonld"
        exporter.export_json(document, out)
        activity = json.loads(out.read_text())["gdpr:hasProcessingActivity"][0]
        assert activity["nova:personalDataCategoriesSource"] == "detected_only"
        assert activity["nova:detectedPersonalDataCategories"] == ["email", "phone"]
        assert activity["nova:missingFields"] == ["personal_data_categories"]

    def test_a_declared_list_is_used_and_the_detected_one_kept(
        self, capsule_dir_with_redaction: Path
    ) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        entry = GDPRRoPAExporter(
            operator_config={"personal_data_categories": ["health data"]}
        ).build_ropa_entry(capsule_dir_with_redaction)
        assert entry.personal_data_categories == ["health data"]
        assert entry.personal_data_categories_source == "operator_declared"
        assert entry.detected_personal_data_categories == ["email", "phone"]
        assert "personal_data_categories" not in entry.missing_fields

    @pytest.mark.parametrize(
        ("value", "categories"),
        [
            ("health data", ["health data"]),
            (("health data",), ["health data"]),
            ("", None),
            ({"health": True}, None),
            (7, None),
            (["health data", 7], None),
        ],
        ids=["string", "tuple", "blank", "mapping", "number", "mixed-list"],
    )
    def test_no_declared_value_fails_the_export(
        self, capsule_dir: Path, value: object, categories: list[str] | None
    ) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        entry = GDPRRoPAExporter(
            operator_config={"personal_data_categories": value}
        ).build_ropa_entry(capsule_dir)
        assert entry.personal_data_categories == (categories or [])
        assert ("personal_data_categories" in entry.missing_fields) is (categories is None)

    def test_no_manifest_and_no_declaration_is_not_examined(self, capsule_dir: Path) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        entry = GDPRRoPAExporter().build_ropa_entry(capsule_dir)
        assert entry.personal_data_categories == []
        assert entry.personal_data_categories_source == "not_examined"
        assert "personal_data_categories" in entry.missing_fields

    def test_build_ropa_document_multiple_capsules(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        cap2 = tmp_path / "cap-ropa-002"
        cap2.mkdir()
        import yaml as _yaml
        with open(cap2 / "capsule.yaml", "w") as f:
            _yaml.dump({"run_id": "run-002"}, f)

        exporter = GDPRRoPAExporter(
            operator_config={"controller_name": "Acme", "controller_contact": "dpo@acme.com"}
        )
        doc = exporter.build_ropa_document([capsule_dir, cap2])
        assert doc.total_entries == 2
        assert len(doc.entries) == 2

    def test_export_json_produces_valid_jsonld(
        self, capsule_dir: Path, tmp_path: Path
    ) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        exporter = GDPRRoPAExporter(
            operator_config={"controller_name": "Acme", "controller_contact": "dpo@acme.com"}
        )
        doc = exporter.build_ropa_document([capsule_dir])
        out = tmp_path / "ropa.jsonld"
        exporter.export_json(doc, out)

        assert out.exists()
        data = json.loads(out.read_text())
        assert data["@type"] == "gdpr:RecordsOfProcessingActivities"
        assert "nova:controllerName" in data
        assert len(data["gdpr:hasProcessingActivity"]) == 1

    def test_missing_capsule_yaml_returns_unknown_run(self, tmp_path: Path) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        empty_dir = tmp_path / "empty-cap"
        empty_dir.mkdir()
        entry = GDPRRoPAExporter().build_ropa_entry(empty_dir)
        assert entry.run_id == "unknown"

    def test_third_country_transfers_from_config(self, capsule_dir: Path) -> None:
        from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

        exporter = GDPRRoPAExporter(
            operator_config={
                "controller_name": "Acme",
                "controller_contact": "dpo@acme.com",
                "third_country_transfers": [
                    {
                        "recipient": "US Analytics Inc",
                        "country": "US",
                        "safeguard": "standard_contractual_clauses",
                    }
                ],
            }
        )
        entry = exporter.build_ropa_entry(capsule_dir)
        assert len(entry.third_country_transfers) == 1
        assert entry.third_country_transfers[0].country == "US"
