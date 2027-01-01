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
"""HIPAA Safe Harbor de-identification proof exporter.

Produces a structured technical evidence artifact documenting whether each of
the 18 HIPAA Safe Harbor identifier categories (45 CFR §164.514(b)(2)) is
absent, redacted, or not assessable from available capsule evidence.

DISCLAIMER: This artifact is technical evidence only.  It is NOT legal advice,
NOT a compliance certification, NOT HHS-approved, and does NOT guarantee that
any Safe Harbor legal standard is met.  Whether the output satisfies your
organisation's specific regulatory requirements must be determined by qualified
legal, compliance, and regulatory professionals.

Status: works today (v0.26.x) — reads capsule redaction evidence files only.
        Expert Determination workflow, NovaSeal signing, and inferred-PHI
        scanning are planned future extensions.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import Field

from novafabric._capsule_fs import (
    CapsuleRequiredFileError,
    read_required_capsule_member,
    read_required_capsule_text,
)
from novafabric._safe_path import publish_bytes
from novafabric.compliance.export._seal_guard import (
    ReportSeal,
    capture_incomplete_reason,
    report_view,
)
from novafabric.compliance.export.models import SealStatusFields, UnverifiedMarker

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: The 18 Safe Harbor identifier categories from 45 CFR §164.514(b)(2).
SAFE_HARBOR_IDENTIFIERS: list[str] = [
    "names",
    "geographic_subdivisions",
    "dates_except_year",
    "telephone_numbers",
    "fax_numbers",
    "email_addresses",
    "social_security_numbers",
    "medical_record_numbers",
    "health_plan_beneficiary_numbers",
    "account_numbers",
    "certificate_license_numbers",
    "vehicle_identifiers",
    "device_identifiers",
    "urls",
    "ip_addresses",
    "biometric_identifiers",
    "full_face_photos",
    "other_unique_identifiers",
]

#: Human-readable labels for each identifier, ordered as in §164.514(b)(2).
IDENTIFIER_LABELS: dict[str, str] = {
    "names": "Names",
    "geographic_subdivisions": "Geographic subdivisions smaller than a state",
    "dates_except_year": "All elements of dates (except year) related to an individual",
    "telephone_numbers": "Telephone numbers",
    "fax_numbers": "Fax numbers",
    "email_addresses": "Electronic mail addresses",
    "social_security_numbers": "Social Security numbers",
    "medical_record_numbers": "Medical record numbers",
    "health_plan_beneficiary_numbers": "Health plan beneficiary numbers",
    "account_numbers": "Account numbers",
    "certificate_license_numbers": "Certificate and license numbers",
    "vehicle_identifiers": (
        "Vehicle identifiers and serial numbers, including license plate numbers"
    ),
    "device_identifiers": "Device identifiers and serial numbers",
    "urls": "Web Universal Resource Locators (URLs)",
    "ip_addresses": "Internet Protocol (IP) addresses",
    "biometric_identifiers": "Biometric identifiers, including finger and voice prints",
    "full_face_photos": "Full-face photographs and any comparable images",
    "other_unique_identifiers": "Any other unique identifying number, characteristic, or code",
}

#: Mapping from PII detector entity type strings to Safe Harbor identifier IDs.
#: Multiple entity-type aliases may map to the same Safe Harbor ID.
_ENTITY_TYPE_MAP: dict[str, str] = {
    # Names
    "PERSON": "names",
    "NAME": "names",
    "PER": "names",
    # Telephone numbers
    "PHONE": "telephone_numbers",
    "PHONE_NUMBER": "telephone_numbers",
    "PHONE_NUMBER_IN_FORMAT_XX": "telephone_numbers",
    # Email
    "EMAIL": "email_addresses",
    "EMAIL_ADDRESS": "email_addresses",
    # SSN
    "SSN": "social_security_numbers",
    "US_SSN": "social_security_numbers",
    "SOCIAL_SECURITY_NUMBER": "social_security_numbers",
    # Medical record numbers
    "MEDICAL_RECORD_NUMBER": "medical_record_numbers",
    "MRN": "medical_record_numbers",
    # IP address
    "IP_ADDRESS": "ip_addresses",
    "IP": "ip_addresses",
    # URL
    "URL": "urls",
    # Account numbers
    "CREDIT_CARD": "account_numbers",
    "BANK_ACCOUNT": "account_numbers",
    "ACCOUNT_NUMBER": "account_numbers",
    # Device identifiers
    "DEVICE_ID": "device_identifiers",
    "MAC_ADDRESS": "device_identifiers",
    # Vehicle
    "LICENSE_PLATE": "vehicle_identifiers",
    "VIN": "vehicle_identifiers",
    # Biometric
    "BIOMETRIC": "biometric_identifiers",
    "FINGERPRINT": "biometric_identifiers",
}

#: What a ``redacted`` status does and does not say. A redaction record shows the
#: instances a detector found, so it cannot show that none was missed.
REDACTED_MEANING: str = (
    "A status of 'redacted' means that at least one detected instance was masked. "
    "Other instances of the same identifier may remain in clear text: the captured "
    "content is not checked for what detection missed."
)

#: Legal disclaimer that MUST appear in every proof artifact.
LEGAL_DISCLAIMER: str = (
    "This artifact is a technical evidence record only. "
    "It is NOT legal advice, NOT a compliance certification, NOT HHS-approved, "
    "and does NOT guarantee HIPAA Safe Harbor sufficiency or any legal de-identification standard. "
    "NovaFabric cannot determine whether an operator has actual knowledge of re-identifiability "
    "from the remaining information (45 CFR §164.514(b)(1)(ii)). "
    "Image, biometric, and free-text inferred PHI assessment may require external expert review. "
    "Whether these capabilities satisfy your organisation's specific regulatory requirements "
    "must be determined by qualified legal, compliance, and regulatory professionals. "
    "Do not rely on this document as legal or compliance guidance. "
    + REDACTED_MEANING
)

#: Standard limitations list included in every proof artifact.
STANDARD_LIMITATIONS: list[str] = [
    "This artifact is technical evidence only and is not legal advice or compliance certification.",
    REDACTED_MEANING,
    "'evidence_status' stays 'incomplete' because detection records are the only evidence "
    "read; 'unreadable_files' lists any of them that could not be read.",
    "NovaFabric cannot determine operator actual knowledge of re-identifiability "
    "(45 CFR §164.514(b)(1)(ii)).",
    "Image, biometric, and free-text inferred PHI assessment may require external expert review.",
    "Detection quality depends on the redaction evidence files present in the capsule directory "
    "and the configured scanners that produced them.",
    "NovaSeal cryptographic signing of this artifact is a planned future extension.",
]

#: Status vocabulary. ``not_present`` and ``present_unredacted`` need a scan of the
#: captured content and are never emitted by :class:`HIPAASafeHarborExporter`.
#: ``redacted`` is :data:`REDACTED_MEANING`, not "every instance".
STATUS_NOT_PRESENT = "not_present"
STATUS_REDACTED = "redacted"
STATUS_PRESENT_UNREDACTED = "present_unredacted"
STATUS_NOT_ASSESSABLE = "not_assessable"

#: Proof-level ``evidence_status``. ``complete`` is reserved for an assessment with
#: more than detection behind it: redaction records say what a detector found, not
#: what it missed. :class:`HIPAASafeHarborExporter` reads nothing else, so it always
#: emits ``incomplete``.
EVIDENCE_COMPLETE = "complete"
EVIDENCE_INCOMPLETE = "incomplete"

#: Added to ``limitations`` when the capture's redaction proof names other rules.
_UNMAPPED_NOTE = (
    "{count} recorded redaction(s) are by rules or maskers that name no Safe Harbor "
    "identifier (such as rules for credentials). They count toward no identifier above."
)

#: Read bound per redaction-evidence file; a larger file is reported unreadable.
_MAX_REDACTION_FILE_BYTES = 64 * 1024 * 1024

#: Identifiers that cannot be assessed from structured text redaction evidence alone.
_NOT_ASSESSABLE_DEFAULT: frozenset[str] = frozenset(
    {
        "full_face_photos",
        "biometric_identifiers",
    }
)

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class HIPAASafeHarborIdentifierAssessment(UnverifiedMarker):
    """Assessment of one Safe Harbor identifier category."""

    identifier: str = Field(..., description="Safe Harbor identifier key (snake_case).")
    label: str = Field(..., description="Human-readable label from §164.514(b)(2).")
    status: str = Field(
        ...,
        description=(
            "One of: 'not_present', 'redacted', 'present_unredacted', 'not_assessable'. "
            "'redacted' means at least one detected instance was masked, not every one."
        ),
    )
    evidence_count: int = Field(
        default=0,
        description="Number of evidence items found in redaction files for this category.",
    )
    redaction_method: str | None = Field(
        default=None,
        description="Source of redaction evidence (e.g. 'redaction_manifest').",
    )
    evidence_refs: list[str] = Field(
        default_factory=list,
        description="References to specific evidence items (file:type pairs).",
    )


class HIPAASafeHarborProof(SealStatusFields):
    """HIPAA Safe Harbor de-identification proof artifact.

    This is a technical evidence record only.  See ``legal_disclaimer`` field.
    """

    schema_version: str = Field(default="1.0", description="Schema version of this proof format.")
    framework: str = Field(
        default="HIPAA Privacy Rule 45 CFR 164.514(b) Safe Harbor",
        description="Regulatory framework assessed.",
    )
    capsule_id: str = Field(..., description="Capsule identifier (directory name or run_id).")
    run_id: str = Field(..., description="Run identifier from capsule.yaml, or 'unknown'.")
    assessment_date: str = Field(
        ..., description="ISO 8601 UTC timestamp of assessment."
    )
    assessment_mode: str = Field(
        default="evidence_artifact_only",
        description=(
            "Assessment mode: 'evidence_artifact_only' means only structured "
            "redaction evidence is examined."
        ),
    )
    legal_disclaimer: str = Field(
        default=LEGAL_DISCLAIMER,
        description="Mandatory legal disclaimer. Must accompany any use of this artifact.",
    )
    identifiers: list[HIPAASafeHarborIdentifierAssessment] = Field(
        default_factory=list,
        description="Assessment for each of the 18 Safe Harbor identifier categories.",
    )
    proof_digest: str = Field(
        default="",
        description=(
            "SHA-256 digest of the canonical JSON of this proof "
            "(without the proof_digest field itself). Format: 'sha256:<hex>'."
        ),
    )
    source_files: list[str] = Field(
        default_factory=list,
        description="Capsule files examined to produce this assessment.",
    )
    unreadable_files: list[str] = Field(
        default_factory=list,
        description=(
            "Redaction-evidence files present in the capsule that could not be read or "
            "parsed, each as '<file>: <reason>'. Their contents are not in this assessment."
        ),
    )
    evidence_status: str = Field(
        default=EVIDENCE_INCOMPLETE,
        description=(
            "'incomplete' from this exporter, because detection records are the only "
            "evidence it reads; 'complete' is reserved. Unread files are in "
            "unreadable_files and an unfinished capture is said in limitations. "
            "Never says whether Safe Harbor is met."
        ),
    )
    expert_determination_ref: str | None = Field(
        default=None,
        description=(
            "Reference to an Expert Determination report (§164.514(c)), if any. "
            "Null when Expert Determination workflow has not been run."
        ),
    )
    limitations: list[str] = Field(
        default=STANDARD_LIMITATIONS,
        description="Known limitations of this assessment.",
    )


# ---------------------------------------------------------------------------
# Exporter
# ---------------------------------------------------------------------------


class HIPAASafeHarborExporter:
    """Generates a HIPAA Safe Harbor de-identification proof for a capsule directory.

    The exporter reads available redaction evidence files from the capsule
    directory and maps PII entity types to Safe Harbor identifier categories.
    Categories with redaction evidence are ``redacted``, which means at least one
    detected instance was masked. Every other category is
    ``not_assessable``: the exporter reads redaction-evidence files, never the
    captured content, so it cannot say an identifier is absent. ``not_present``
    and ``present_unredacted`` are reserved for a scan of the content (planned);
    this exporter emits neither (review compliance-privacy-03).

    No ML dependencies.  No cloud API calls.  Read-only access to capsule files.

    Args:
        not_assessable_ids: Set of Safe Harbor identifier IDs to mark as
            ``not_assessable`` by default (images, biometrics).  Override to
            expand or narrow the default set.
        assessment_datetime: Fixed datetime for use in tests.  If ``None``,
            the current UTC time is used.
    """

    def __init__(
        self,
        not_assessable_ids: frozenset[str] | None = None,
        assessment_datetime: datetime | None = None,
    ) -> None:
        self._not_assessable = (
            not_assessable_ids
            if not_assessable_ids is not None
            else _NOT_ASSESSABLE_DEFAULT
        )
        self._assessment_datetime = assessment_datetime

    def build_proof(self, capsule_dir: Path) -> HIPAASafeHarborProof:
        """Build a :class:`HIPAASafeHarborProof` from *capsule_dir*.

        Args:
            capsule_dir: Path to an unpacked capsule directory.

        Returns:
            A fully populated :class:`HIPAASafeHarborProof` including all 18
            identifier categories and a ``proof_digest``. Over a broken seal it is
            still built, with ``seal_status`` set and every assessment marked
            ``unverifiable``.
        """
        with report_view(capsule_dir) as (view, seal):
            return self._build_proof(view, seal)

    def _build_proof(self, capsule_dir: Path, seal: ReportSeal) -> HIPAASafeHarborProof:
        manifest = self._load_manifest(capsule_dir)
        from novafabric.registry.runs_cache import run_id_of  # noqa: PLC0415

        run_id = run_id_of(manifest, capsule_dir.name, absent="unknown")
        capsule_id: str = capsule_dir.name

        redaction_data, source_files, unreadable = self._load_redaction_evidence(capsule_dir)
        if (capsule_dir / "capsule.yaml").exists():
            source_files = ["capsule.yaml"] + [f for f in source_files if f != "capsule.yaml"]

        # Map entity types -> Safe Harbor IDs, counting evidence per ID
        redacted_ids: dict[str, list[str]] = {}  # id -> list of evidence_refs
        unmapped = 0  # redactions that are evidence about no identifier
        for entry_type, source_label in redaction_data:
            if entry_type is None:
                unmapped += 1
                continue
            safe_harbor_id = _ENTITY_TYPE_MAP.get(entry_type.upper(), "other_unique_identifiers")
            redacted_ids.setdefault(safe_harbor_id, [])
            redacted_ids[safe_harbor_id].append(source_label)

        assessment_date = (
            self._assessment_datetime or datetime.now(timezone.utc)
        ).isoformat()

        identifiers: list[HIPAASafeHarborIdentifierAssessment] = []
        for ident_id in SAFE_HARBOR_IDENTIFIERS:
            label = IDENTIFIER_LABELS[ident_id]
            if ident_id in self._not_assessable:
                assessment = HIPAASafeHarborIdentifierAssessment(
                    identifier=ident_id,
                    label=label,
                    status=STATUS_NOT_ASSESSABLE,
                    evidence_count=0,
                    redaction_method=None,
                    evidence_refs=[],
                )
            elif ident_id in redacted_ids:
                refs = redacted_ids[ident_id]
                assessment = HIPAASafeHarborIdentifierAssessment(
                    identifier=ident_id,
                    label=label,
                    status=STATUS_REDACTED,
                    evidence_count=len(refs),
                    redaction_method="redaction_manifest",
                    evidence_refs=refs,
                )
            else:
                # Review compliance-privacy-03: no redaction evidence says nothing
                # about the content — this exporter reads evidence files, never the
                # captured streams. ``not_present`` is a factual negative only a scan
                # of the content could support, so it is never inferred here.
                assessment = HIPAASafeHarborIdentifierAssessment(
                    identifier=ident_id,
                    label=label,
                    status=STATUS_NOT_ASSESSABLE,
                    evidence_count=0,
                    redaction_method=None,
                    evidence_refs=[],
                )
            identifiers.append(assessment)

        if seal.broken:
            identifiers = [a.model_copy(update=seal.marker()) for a in identifiers]

        incomplete = capture_incomplete_reason(capsule_dir)
        limitations = [*STANDARD_LIMITATIONS, incomplete] if incomplete else STANDARD_LIMITATIONS
        if unmapped:
            limitations = [*limitations, _UNMAPPED_NOTE.format(count=unmapped)]

        proof = HIPAASafeHarborProof(
            seal_status=seal.status,
            seal_reason=seal.reason,
            capsule_id=capsule_id,
            run_id=run_id,
            assessment_date=assessment_date,
            identifiers=identifiers,
            source_files=source_files,
            unreadable_files=unreadable,
            # Detection records are all this exporter reads, so it can never show
            # that the evidence is complete, however many of them were readable.
            evidence_status=EVIDENCE_INCOMPLETE,
            limitations=limitations,
            proof_digest="",  # computed below
        )

        proof.proof_digest = self._compute_digest(proof)
        return proof

    def export_json(
        self, proof: HIPAASafeHarborProof, output_path: Path, *, chosen: bool = True
    ) -> Path:
        """Write *proof* as JSON to *output_path*, once it is rendered.

        Args:
            proof: The proof artifact to write.
            output_path: Destination path.
            chosen: ``False`` for a default name inside a capsule: nothing is
                written through a link or a hard link there.

        Returns:
            The path written.
        """
        from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

        check_export_target(output_path)
        data = proof.model_dump_json(indent=2).encode("utf-8")
        return publish_bytes(output_path, data, chosen=chosen)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _load_manifest(self, capsule_dir: Path) -> dict[str, Any]:
        """Load capsule.yaml; return empty dict if absent.

        Present but unusable (a link, FIFO, directory) raises
        :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`.
        """
        text = read_required_capsule_member(
            capsule_dir / "capsule.yaml", operation="compliance export"
        )
        if text is None:
            return {}
        try:

            from novafabric import _bounded_yaml  # noqa: PLC0415

            data = _bounded_yaml.safe_load(text)
            return data if isinstance(data, dict) else {}
        except _bounded_yaml.YamlLimitError:
            raise
        except Exception:
            return {}

    def _load_redaction_evidence(
        self, capsule_dir: Path
    ) -> tuple[list[tuple[str | None, str]], list[str], list[str]]:
        """Read all supported redaction evidence files from *capsule_dir*.

        Returns a tuple of:
        - List of (entity_type, source_label) tuples found across all files;
          an entity type of ``None`` is a redaction that counts for no identifier.
        - List of source file names that were found and read.
        - List of ``'<file>: <reason>'`` for files present but unreadable or
          malformed. Their contents are not in the assessment, so the caller
          must not present the evidence as complete.
        """
        redaction_entries: list[tuple[str | None, str]] = []
        source_files_found: list[str] = []
        unreadable: list[str] = []

        # Standard redaction manifest filenames (in preference order), then the
        # legal-hold copy at legal_hold/<capsule_dir_name>/redaction-manifest.json.
        candidates = [
            "redaction_manifest.json",
            "redaction-manifest.json",
            "redaction-proof.json",
            f"legal_hold/{capsule_dir.name}/redaction-manifest.json",
        ]

        from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
            redaction_proof_not_covered,
        )

        for rel in candidates:
            if rel == "redaction-proof.json" and redaction_proof_not_covered(capsule_dir):
                unreadable.append(f"{rel}: not covered by the capsule's seal")
                continue
            entries, problem = self._parse_redaction_file(capsule_dir, rel)
            if problem is not None:
                unreadable.append(f"{rel}: {problem}")
            elif entries:
                redaction_entries.extend(entries)
                source_files_found.append(rel)

        return redaction_entries, source_files_found, unreadable

    def _parse_redaction_file(
        self, capsule_dir: Path, rel: str
    ) -> tuple[list[tuple[str | None, str]], str | None]:
        """Parse redaction evidence JSON file *rel* of *capsule_dir*.

        Supports three formats:
        - ``{"redacted_items": [{"pii_type": "EMAIL"}, ...]}`` (legacy flat format)
        - ``{"entries": [{"detection_rule_id": "EMAIL"}, ...]}`` (RedactionManifest format)
        - ``{"findings": [{"rule_id": "jwt"}, ...]}`` (the capture's redaction proof).
          Its rules find credentials, so a finding counts for an identifier only
          when the rule is named for one; any other is returned with ``None``.

        Returns ``(entries, problem)``: the (entity_type, source_label) tuples, and
        ``None`` or the reason a file that is present could not be used (a link,
        special or over-size file, not UTF-8, not JSON, not an object, or a
        section that is not a list). An absent file is ``([], None)``.
        """
        results: list[tuple[str | None, str]] = []
        try:
            text = read_required_capsule_text(
                capsule_dir,
                rel,
                operation="compliance export",
                max_bytes=_MAX_REDACTION_FILE_BYTES,
                errors="strict",
            )
        except CapsuleRequiredFileError:
            # A fixed reason: the exception text carries the absolute capsule path,
            # which must not enter the proof (or make its digest host-dependent).
            return results, (
                "not a readable regular UTF-8 file (a link, special or over-size file, "
                "or invalid UTF-8)"
            )
        if text is None:
            return results, None
        try:
            data = json.loads(text)
        # ValueError: not JSON, or an integer over Python's digit limit;
        # RecursionError: nesting deeper than the parser follows.
        except (ValueError, RecursionError):
            return results, "not valid JSON"

        if not isinstance(data, dict):
            return results, "not a JSON object"
        sections = {
            key: data.get(key, [])
            for key in ("redacted_items", "entries", "findings", "masker_findings")
        }
        for key, value in sections.items():
            if not isinstance(value, list):
                return results, f"'{key}' is not a list"

        # Format 1: {"redacted_items": [...]}
        for item in sections["redacted_items"]:
            pii_type = item.get("pii_type", "") if isinstance(item, dict) else ""
            if isinstance(pii_type, str) and pii_type:
                results.append((pii_type.upper(), f"{rel}:{pii_type}"))

        # Format 2: {"entries": [...]} (RedactionManifest schema)
        for entry in sections["entries"]:
            rule_id = entry.get("detection_rule_id", "") if isinstance(entry, dict) else ""
            if isinstance(rule_id, str) and rule_id:
                results.append((rule_id.upper(), f"{rel}:{rule_id}"))

        # Format 3: the capture's own proof, {"findings": [...]} from its rules and
        # {"masker_findings": [...]} from opt-in maskers (``email-address``). An unknown
        # name is not "any other unique identifying number": a masked API key says
        # nothing about the individual.
        for section, name_key in (("findings", "rule_id"), ("masker_findings", "pattern_id")):
            for finding in sections[section]:
                name = finding.get(name_key, "") if isinstance(finding, dict) else ""
                if isinstance(name, str) and name:
                    entity = name.upper().replace("-", "_")
                    known = entity if entity in _ENTITY_TYPE_MAP else None
                    results.append((known, f"{rel}:{name}"))

        return results, None

    @staticmethod
    def _compute_digest(proof: HIPAASafeHarborProof) -> str:
        """Compute SHA-256 over the canonical JSON of *proof* without ``proof_digest``.

        The digest is deterministic for fixed input.
        """
        payload = proof.model_dump(mode="json")
        payload.pop("proof_digest", None)
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        digest_hex = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return f"sha256:{digest_hex}"
