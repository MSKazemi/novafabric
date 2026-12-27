# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""GDPR Art.30 Records of Processing Activities (RoPA) exporter (cap-007).

Implements the mandatory record-keeping obligation under Regulation (EU) 2016/679
Article 30. Derives RoPA entries from capsule metadata, evidence bundles, and
the asset registry.

Status: cap-007 ships with fields derivable from capsule data. Fields requiring
an external Data Protection Officer (DPO) registry are operator-declared stubs.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from novafabric._capsule_fs import read_capsule_member_or_none, read_required_capsule_member
from novafabric._capsule_incomplete import record_incomplete_reason
from novafabric._safe_path import publish_text

from ._seal_guard import seal_is_valid_or_refuse, sealed_export

#: The value of a field only the operator can state, when they have not.
_REQUIRED = "OPERATOR_DECLARED_REQUIRED"

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class RoPATransfer(BaseModel):
    """GDPR Art.30(1)(e) — third country or international organisation transfer."""
    recipient: str
    country: str
    safeguard: str = "standard_contractual_clauses"
    reference: str = ""


class RoPAEntry(BaseModel):
    """A single Art.30 processing activity record.

    Maps to EU GDPR Art.30(1) and Art.30(2) obligations.
    """
    # Art.30(1)(a)
    controller_name: str
    controller_contact: str
    # Art.30(1)(b)
    processing_purposes: list[str]
    legal_basis: str = _REQUIRED
    # Art.30(1)(c)
    data_subject_categories: list[str]
    # Art.30(1)(d)
    personal_data_categories: list[str]
    #: ``operator_declared``: the operator's list. ``detected_only``: what redaction
    #: found in this run, which may not be all of it. ``not_examined``: no readable
    #: redaction manifest, so an empty list says nothing.
    personal_data_categories_source: Literal[
        "operator_declared", "detected_only", "not_examined"
    ] = "detected_only"
    #: What redaction found, kept beside a declared list so neither hides the other.
    detected_personal_data_categories: list[str] = Field(default_factory=list)
    # Art.30(1)(e)
    recipient_categories: list[str] = Field(default_factory=list)
    third_country_transfers: list[RoPATransfer] = Field(default_factory=list)
    # Art.30(1)(f)
    retention_period: str = "until_capsule_deletion"
    # Art.30(1)(g)
    security_measures: list[str] = Field(default_factory=list)
    # Derived from capsule
    capsule_id: str
    run_id: str
    asset_id: str | None = None
    schema_version: str = "1.0.0"
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # Completeness
    completeness: str = "partial"
    missing_fields: list[str] = Field(default_factory=list)


class RoPADocument(BaseModel):
    """Container for one or more RoPA entries (Art.30 register)."""
    controller_name: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    schema_version: str = "1.0.0"
    entries: list[RoPAEntry] = Field(default_factory=list)
    total_entries: int = 0
    completeness_summary: dict[str, int] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Exporter
# ---------------------------------------------------------------------------

class GDPRRoPAExporter:
    """Derives a GDPR Art.30 RoPA entry from a capsule directory.

    Fields directly derivable from the capsule are populated automatically.
    Fields requiring operator configuration (controller name, DPO contact,
    purposes, legal basis, data-subject categories, personal data categories) are
    populated from *operator_config* or left with an explicit ``missing_fields``
    marker. Without a declared ``personal_data_categories`` the entry lists what
    redaction detected and still marks the field missing: detection cannot show
    which categories were processed.

    ``third_country_transfers`` comes from *operator_config* only and has no such
    marker: an empty list means none were supplied, not that none happened. A
    capsule does not establish where data was sent, stored or processed.
    """

    def __init__(self, operator_config: dict[str, Any] | None = None) -> None:
        self._cfg = operator_config or {}

    @sealed_export()
    def build_ropa_entry(self, capsule_dir: Path) -> RoPAEntry:
        """Build a single RoPA entry from *capsule_dir*.

        Args:
            capsule_dir: Path to an unpacked capsule directory containing
                ``capsule.yaml``.

        Returns:
            A populated :class:`RoPAEntry`.

        Raises:
            CapsuleSealInvalidError: the capsule carries a ``.seal`` that fails
                verification. Refused, not listed as merely unsigned: a broken seal
                is evidence the capsule changed after it was sealed. A capsule that
                was never sealed still exports, without the signing measure.
        """
        # Tri-state, not capsule_seal_verifies (which is False for both "never
        # sealed" and "sealed, then edited").
        sealed = seal_is_valid_or_refuse(capsule_dir)
        manifest = self._load_manifest(capsule_dir)

        from novafabric.registry.runs_cache import run_id_of  # noqa: PLC0415

        run_id = run_id_of(manifest, capsule_dir.name, absent="unknown")
        asset_id = manifest.get("asset_id")

        # What redaction detected, if a manifest records it.
        detected = self._derive_personal_data_categories(capsule_dir)

        # Security measures: only what this capsule shows (review
        # compliance-privacy-12). Signing was listed "always", and a "seal.json"
        # nothing writes stood for an RFC 3161 timestamp. Likewise any file named
        # evidence_bundle.json (nothing writes one into a capsule, and nothing
        # here checked it) used to add "evidence_bundle_integrity".
        security: list[str] = []
        if sealed:
            security.append("dsse_envelope_signing")

        # Identify missing fields.
        missing: list[str] = []
        controller_name = self._cfg.get("controller_name", "")
        controller_contact = self._cfg.get("controller_contact", "")
        if not controller_name:
            missing.append("controller_name")
            controller_name = _REQUIRED
        if not controller_contact:
            missing.append("controller_contact")
            controller_contact = _REQUIRED

        # A capsule records none of these. A default would state, in the register,
        # a purpose or legal basis that nobody chose.
        purposes = self._cfg.get("processing_purposes")
        legal_basis = self._cfg.get("legal_basis")
        subjects = self._cfg.get("data_subject_categories")
        for name, value in (
            ("processing_purposes", purposes),
            ("legal_basis", legal_basis),
            ("data_subject_categories", subjects),
        ):
            if not value:
                missing.append(name)
        # A detected list is not the register's list: what detection missed was
        # processed too. No readable record is "not examined", not "no personal data".
        declared = self._declared_data_categories()
        source: Literal["operator_declared", "detected_only", "not_examined"]
        if declared:
            categories, source = declared, "operator_declared"
        else:
            categories = detected or []
            source = "not_examined" if detected is None else "detected_only"
            missing.append("personal_data_categories")

        incomplete = record_incomplete_reason(capsule_dir)
        if incomplete:
            missing.append(incomplete)

        third_country = [
            RoPATransfer(**t) for t in self._cfg.get("third_country_transfers", [])
        ]

        completeness = "complete" if not missing else "partial"

        return RoPAEntry(
            controller_name=controller_name,
            controller_contact=controller_contact,
            processing_purposes=purposes or [_REQUIRED],
            legal_basis=legal_basis or _REQUIRED,
            data_subject_categories=subjects or [_REQUIRED],
            personal_data_categories=categories,
            personal_data_categories_source=source,
            detected_personal_data_categories=detected or [],
            recipient_categories=self._cfg.get("recipient_categories", []),
            third_country_transfers=third_country,
            retention_period=self._cfg.get("retention_period", "until_capsule_deletion"),
            security_measures=security,
            capsule_id=str(capsule_dir.name),
            run_id=run_id,
            asset_id=asset_id,
            completeness=completeness,
            missing_fields=missing,
        )

    def build_ropa_document(
        self,
        capsule_dirs: list[Path],
    ) -> RoPADocument:
        """Build a full RoPA register from multiple capsule directories."""
        controller_name = self._cfg.get("controller_name", _REQUIRED)
        entries = [self.build_ropa_entry(d) for d in capsule_dirs]
        summary: dict[str, int] = {"complete": 0, "partial": 0, "missing": 0}
        for e in entries:
            summary[e.completeness] = summary.get(e.completeness, 0) + 1

        return RoPADocument(
            controller_name=controller_name,
            entries=entries,
            total_entries=len(entries),
            completeness_summary=summary,
        )

    def export_json(
        self, document: RoPADocument, output_path: Path, *, chosen: bool = True
    ) -> Path:
        """Write the RoPA document as JSON-LD to *output_path*.

        *chosen* is ``False`` for a name the caller made: nothing is written
        through a link or a hard link there.
        """
        from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

        check_export_target(output_path)
        payload = {
            "@context": {
                "gdpr": "https://w3id.org/dpv/dpv-gdpr#",
                "nova": "https://novafabric.dev/schema/ropa/v1#",
            },
            "@type": "gdpr:RecordsOfProcessingActivities",
            "nova:generatedAt": document.generated_at.isoformat(),
            "nova:schemaVersion": document.schema_version,
            "nova:controllerName": document.controller_name,
            "nova:totalEntries": document.total_entries,
            "nova:completenessSummary": document.completeness_summary,
            "gdpr:hasProcessingActivity": [
                self._entry_to_jsonld(e) for e in document.entries
            ],
        }
        text = json.dumps(payload, indent=2, default=str)
        return publish_text(output_path, text, chosen=chosen, parents=True)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _load_manifest(self, capsule_dir: Path) -> dict[str, Any]:
        # Absent manifest = no data. A manifest that is present but is not a
        # readable regular file (a directory, link, FIFO) is an error, never an
        # empty export: read_required_capsule_member raises for it.
        text = read_required_capsule_member(
            capsule_dir / "capsule.yaml", operation="compliance export"
        )
        if text is None:
            return {}

        from novafabric import _bounded_yaml  # noqa: PLC0415

        return _bounded_yaml.safe_load(text) or {}

    def _declared_data_categories(self) -> list[str]:
        """``operator_config["personal_data_categories"]``, empty when not declared.

        This key was ignored before it was read, so no value may start to fail the
        export: a string is one category, and anything but names declares nothing.
        """
        value = self._cfg.get("personal_data_categories")
        names = [value] if isinstance(value, str) else value
        if not isinstance(names, (list, tuple)):
            return []
        if not all(isinstance(n, str) and n.strip() for n in names):
            return []
        return list(names)

    def _derive_personal_data_categories(self, capsule_dir: Path) -> list[str] | None:
        """Infer personal data categories from the redaction manifest.

        ``None`` when there is no manifest or it cannot be read.

        Capture writes the hyphenated RedactionManifest whose records live under
        ``entries[].detection_rule_id``; we also accept the legacy underscore
        filename and the legacy ``redacted_items[].pii_type`` shape.
        """
        redaction_path = capsule_dir / "redaction-manifest.json"
        if not redaction_path.exists():
            redaction_path = capsule_dir / "redaction_manifest.json"
        if not redaction_path.exists():
            return None
        try:
            capsule_text = (
                read_capsule_member_or_none(redaction_path, operation="compliance export") or ""
            )
            data = json.loads(capsule_text)
            sections = [data[k] for k in ("entries", "redacted_items") if k in data]
            if not sections or not all(isinstance(s, list) for s in sections):
                return None
            types: set[str] = set()
            for entry in data.get("entries", []):
                rule = entry.get("detection_rule_id", "")
                if rule:
                    types.add(rule.lower())
            for item in data.get("redacted_items", []):  # legacy shape
                pii_type = item.get("pii_type", "")
                if pii_type:
                    types.add(pii_type.lower())
            return sorted(types)
        except Exception:
            return None

    def _entry_to_jsonld(self, entry: RoPAEntry) -> dict[str, Any]:
        return {
            "@type": "gdpr:ProcessingActivity",
            "nova:capsuleId": entry.capsule_id,
            "nova:runId": entry.run_id,
            "gdpr:hasController": {
                "gdpr:hasName": entry.controller_name,
                "gdpr:hasContact": entry.controller_contact,
            },
            "gdpr:hasPurpose": entry.processing_purposes,
            "gdpr:hasLegalBasis": entry.legal_basis,
            "gdpr:hasDataSubjectCategory": entry.data_subject_categories,
            "gdpr:hasPersonalDataCategory": entry.personal_data_categories,
            "nova:personalDataCategoriesSource": entry.personal_data_categories_source,
            "nova:detectedPersonalDataCategories": entry.detected_personal_data_categories,
            "gdpr:hasRetentionPeriod": entry.retention_period,
            "gdpr:hasTechnicalMeasure": entry.security_measures,
            "nova:completeness": entry.completeness,
            "nova:missingFields": entry.missing_fields,
        }
