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
"""NIST GenAI Profile + CSA Agentic Profile mapper (ADR-0107 §NF-097).

**Extends** the shipped NIST-RMF evidence
(:class:`~novafabric.compliance.export.nist_rmf.NISTRMFReport`) — it does not restate it —
to two overlay profiles:

* the **NIST GenAI Profile** (NIST AI 600-1) four focus areas — Governance, Content
  Provenance, Pre-deployment Testing, Incident Disclosure — each listed under one of the
  base report's RMF functions; a focus area is *auto-evidenced* only when the base report
  carries a positive, recorded metric that measures that area (Governance: GV-1.1;
  Pre-deployment Testing: MS-2.5, MS-2.6; Content Provenance and Incident Disclosure have
  none and need their evidence kind); and
* the **CSA Agentic Profile** subcategory actions (agent identity, tool authorization,
  action governance, memory integrity, human oversight, incident response), mapped to the
  governance evidence present for the deployment.

Every mapping is ``evidenced`` / ``not_evidenced`` / ``declared`` with an ADR-0197
``evidence_source`` — a pure projection (reusing the ``control_attestation`` pattern),
never a fabrication. Pure-code and offline; zero new dependencies. This completes
ADR-0107's exporter set.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, Field

from novafabric.compliance.export.nist_rmf import CAPTURE_INCOMPLETE_MARK, NISTRMFReport
from novafabric.compliance.export.provenance import EvidenceSource

#: NIST GenAI Profile focus areas, each listed under a base RMF function, plus a fallback
#: evidence kind. Which base metrics auto-evidence an area is :data:`_AREA_METRICS`.
NIST_GENAI_FOCUS_AREAS: tuple[dict[str, str], ...] = (
    {"id": "governance", "title": "Governance", "rmf_function": "GOVERN",
     "evidence_kind": "governance_policy"},
    {"id": "content_provenance", "title": "Content Provenance", "rmf_function": "MANAGE",
     "evidence_kind": "content_marking"},
    {"id": "predeployment_testing", "title": "Pre-deployment Testing", "rmf_function": "MEASURE",
     "evidence_kind": "eval_gate"},
    {"id": "incident_disclosure", "title": "Incident Disclosure", "rmf_function": "MANAGE",
     "evidence_kind": "incident_record"},
)

#: CSA Agentic Profile subcategory actions, mapped to shipped governance-evidence surfaces.
#: CSA publications are copyrighted: the ids are NovaFabric's own keys, and each title is
#: a short NovaFabric description of the evidence checked, never CSA's wording.
#: ``tests/compliance/test_no_licensed_standard_titles.py`` holds this.
CSA_AGENTIC_SUBCATEGORIES: tuple[dict[str, str], ...] = (
    {"id": "agent_identity", "title": "Which agent acted, and how it was identified",
     "evidence_kind": "agent_identity"},
    {"id": "tool_authorization", "title": "Which tools an agent was allowed to call",
     "evidence_kind": "tool_permissions"},
    {"id": "action_governance", "title": "Approval recorded before an agent acted",
     "evidence_kind": "approval_gate"},
    {"id": "memory_integrity", "title": "Sealed record of what entered agent memory",
     "evidence_kind": "memory_seal"},
    {"id": "human_oversight", "title": "What a person saw and decided about an action",
     "evidence_kind": "hitl_facet"},
    {"id": "incident_response", "title": "Recorded incidents and how they were handled",
     "evidence_kind": "incident_record"},
)

#: Measurement methods that read a recorded artifact. A metric derived from a
#: default (``capsule_derived`` with the field absent), from a file's mere
#: presence, or marked not captured is not evidence of anything (review
#: compliance-privacy-11).
_EVIDENCING_METHODS = frozenset({
    "audit_coverage_json", "eval_result_json", "regression_report_json",
    "redaction_manifest_json",
})


#: The base-report metrics that bear on each focus area. A metric evidences only the
#: area it measures, not every area that shares its RMF function: the MANAGE function's
#: one recorded metric is MG-2.2 (a count of PII redaction records), which says nothing
#: about content marking or incident disclosure, yet one redaction entry used to mark
#: both evidenced. Those two areas have no base metric and are evidenced only by their
#: evidence kind.
_AREA_METRICS: dict[str, frozenset[str]] = {
    "governance": frozenset({"GV-1.1"}),
    "content_provenance": frozenset(),
    "predeployment_testing": frozenset({"MS-2.5", "MS-2.6"}),
    "incident_disclosure": frozenset(),
}


def _area_evidenced(report: NISTRMFReport, area_id: str) -> bool:
    """True when a metric that measures *area_id* is positive and read from a recorded
    artifact. Never for a base report on an incomplete capsule."""
    if CAPTURE_INCOMPLETE_MARK in report.missing_evidence:
        return False
    metric_ids = _AREA_METRICS.get(area_id, frozenset())
    return any(
        m.metric_id in metric_ids
        and m.measurement_method in _EVIDENCING_METHODS
        and m.value is not None
        and m.value > 0
        for m in report.metrics
    )


_RMF_SCORE_ATTR = {
    "GOVERN": "govern_score",
    "MAP": "map_score",
    "MEASURE": "measure_score",
    "MANAGE": "manage_score",
}


class ProfileMappingStatus(str, Enum):
    """The evidentiary status of a profile focus area / subcategory."""

    evidenced = "evidenced"
    not_evidenced = "not_evidenced"
    declared = "declared"


class ProfileMapping(BaseModel):
    """One focus area or subcategory mapped to the deployment's evidence."""

    area: str
    title: str
    profile: str  # "nist_genai" | "csa_agentic"
    status: ProfileMappingStatus
    provenance: EvidenceSource
    evidence_kind: str | None = None
    rmf_function: str | None = None


class GenAiCsaProfileReport(BaseModel):
    """NIST GenAI + CSA Agentic overlay over a base NIST-RMF report."""

    base_capsule_id: str
    base_run_id: str
    mappings: list[ProfileMapping] = Field(default_factory=list)
    evidenced_count: int = 0
    generated_at: str


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve(
    *,
    area_id: str,
    evidence_kind: str,
    auto_evidenced: bool,
    present: set[str],
    declared: set[str],
) -> tuple[ProfileMappingStatus, EvidenceSource]:
    if area_id in declared:
        return ProfileMappingStatus.declared, EvidenceSource.operator_asserted
    if auto_evidenced or evidence_kind in present:
        return ProfileMappingStatus.evidenced, EvidenceSource.operator_asserted
    return ProfileMappingStatus.not_evidenced, EvidenceSource.unverifiable


def build_genai_csa_profile(
    rmf_report: NISTRMFReport,
    *,
    present_evidence: Iterable[str],
    declared: Iterable[str] | None = None,
) -> GenAiCsaProfileReport:
    """Map a base NIST-RMF report to the GenAI + CSA Agentic profiles.

    A GenAI focus area is ``evidenced`` when the base report carries a positive metric that
    measures that area (:data:`_AREA_METRICS`), read from a recorded artifact (extending the
    shipped evidence), **or** its evidence kind is in
    ``present_evidence``. A CSA subcategory is ``evidenced`` when its evidence kind is
    present. Anything in ``declared`` is ``declared`` (operator-asserted, unbacked); the
    rest is an honest ``not_evidenced`` gap.
    """
    present = set(present_evidence)
    declared_set = set(declared or ())
    mappings: list[ProfileMapping] = []

    for area in NIST_GENAI_FOCUS_AREAS:
        rmf_function = area["rmf_function"]
        status, provenance = _resolve(
            area_id=area["id"],
            evidence_kind=area["evidence_kind"],
            # A function score says nothing about an area: GOVERN is never None, because
            # "no seal" is itself a metric. Only a metric that measures this area, read
            # from a recorded artifact, evidences it.
            auto_evidenced=_area_evidenced(rmf_report, area["id"]),
            present=present,
            declared=declared_set,
        )
        mappings.append(
            ProfileMapping(
                area=area["id"],
                title=area["title"],
                profile="nist_genai",
                status=status,
                provenance=provenance,
                evidence_kind=area["evidence_kind"],
                rmf_function=rmf_function,
            )
        )

    for sub in CSA_AGENTIC_SUBCATEGORIES:
        status, provenance = _resolve(
            area_id=sub["id"],
            evidence_kind=sub["evidence_kind"],
            auto_evidenced=False,
            present=present,
            declared=declared_set,
        )
        mappings.append(
            ProfileMapping(
                area=sub["id"],
                title=sub["title"],
                profile="csa_agentic",
                status=status,
                provenance=provenance,
                evidence_kind=sub["evidence_kind"],
            )
        )

    evidenced = sum(1 for m in mappings if m.status is ProfileMappingStatus.evidenced)
    return GenAiCsaProfileReport(
        base_capsule_id=rmf_report.capsule_id,
        base_run_id=rmf_report.run_id,
        mappings=mappings,
        evidenced_count=evidenced,
        generated_at=_now(),
    )


__all__: list[str] = [
    "CSA_AGENTIC_SUBCATEGORIES",
    "GenAiCsaProfileReport",
    "NIST_GENAI_FOCUS_AREAS",
    "ProfileMapping",
    "ProfileMappingStatus",
    "build_genai_csa_profile",
]
