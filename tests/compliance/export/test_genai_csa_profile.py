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
"""ADR-0107 §NF-097 — NIST GenAI Profile + CSA Agentic Profile mapper.

Extends the *shipped* NIST-RMF evidence (``NISTRMFReport``) to the NIST GenAI Profile's
four focus areas and the CSA Agentic Profile subcategory actions. A focus area is
auto-evidenced from a recorded base metric that measures it; anything else is mapped
against the governance evidence present, and marked evidenced / not_evidenced / declared
— never fabricated.
"""

from __future__ import annotations

from pathlib import Path

from novafabric.compliance.export.genai_csa_profile import (
    CSA_AGENTIC_SUBCATEGORIES,
    NIST_GENAI_FOCUS_AREAS,
    ProfileMappingStatus,
    build_genai_csa_profile,
)
from novafabric.compliance.export.nist_rmf import NISTRMFReport, RMFMetric
from novafabric.compliance.export.provenance import EvidenceSource


def _report(**scores: float) -> NISTRMFReport:
    return NISTRMFReport(capsule_id="cap-1", run_id="run-1", **scores)


class TestGenAiFocusAreas:
    def test_governance_area_auto_evidenced_from_base_govern_score(self) -> None:
        coverage = RMFMetric(
            metric_id="GV-1.1", name="Policy Coverage", rmf_function="GOVERN",
            risk_category="transparency", value=0.8, measurement_method="audit_coverage_json",
            data_source="audit_coverage.json",
        )
        base = _report(govern_score=0.8)
        base.metrics.append(coverage)
        report = build_genai_csa_profile(base, present_evidence=set())
        gov = next(m for m in report.mappings if m.area == "governance")
        assert gov.status is ProfileMappingStatus.evidenced
        assert gov.provenance is EvidenceSource.operator_asserted

    def test_area_not_evidenced_without_score_or_evidence(self) -> None:
        report = build_genai_csa_profile(_report(), present_evidence=set())
        gov = next(m for m in report.mappings if m.area == "governance")
        assert gov.status is ProfileMappingStatus.not_evidenced
        assert gov.provenance is EvidenceSource.unverifiable

    def test_content_provenance_evidenced_from_present_evidence(self) -> None:
        report = build_genai_csa_profile(_report(), present_evidence={"content_marking"})
        cp = next(m for m in report.mappings if m.area == "content_provenance")
        assert cp.status is ProfileMappingStatus.evidenced

    def test_redaction_records_evidence_no_provenance_or_disclosure(self) -> None:
        """MG-2.2 is the MANAGE function's one recorded metric, a count of PII
        redaction records. It used to mark content provenance and incident disclosure
        evidenced, because both areas sit under MANAGE."""
        base = _report(manage_score=1.0)
        base.metrics.append(RMFMetric(
            metric_id="MG-2.2", name="PII Redaction Records", rmf_function="MANAGE",
            risk_category="privacy", value=1.0, measurement_method="redaction_manifest_json",
            data_source="redaction-manifest.json",
        ))
        report = build_genai_csa_profile(base, present_evidence=set())
        statuses = {m.area: m.status for m in report.mappings if m.profile == "nist_genai"}
        assert statuses["content_provenance"] is ProfileMappingStatus.not_evidenced
        assert statuses["incident_disclosure"] is ProfileMappingStatus.not_evidenced
        assert report.evidenced_count == 0

    def test_incident_disclosure_evidenced_from_present_evidence(self) -> None:
        report = build_genai_csa_profile(_report(), present_evidence={"incident_record"})
        inc = next(m for m in report.mappings if m.area == "incident_disclosure")
        assert inc.status is ProfileMappingStatus.evidenced

    def test_eval_metric_evidences_testing_and_nothing_else(self) -> None:
        base = _report(measure_score=0.9)
        base.metrics.append(RMFMetric(
            metric_id="MS-2.5", name="Eval Performance Score", rmf_function="MEASURE",
            risk_category="robustness", value=0.9, measurement_method="eval_result_json",
            data_source="eval_result.json",
        ))
        report = build_genai_csa_profile(base, present_evidence=set())
        evidenced = {
            m.area for m in report.mappings if m.status is ProfileMappingStatus.evidenced
        }
        assert evidenced == {"predeployment_testing"}

    def test_a_zero_metric_evidences_nothing(self) -> None:
        base = _report(govern_score=0.0)
        base.metrics.append(RMFMetric(
            metric_id="GV-1.1", name="Policy Coverage", rmf_function="GOVERN",
            risk_category="transparency", value=0.0, measurement_method="audit_coverage_json",
            data_source="audit_coverage.json",
        ))
        report = build_genai_csa_profile(base, present_evidence=set())
        gov = next(m for m in report.mappings if m.area == "governance")
        assert gov.status is ProfileMappingStatus.not_evidenced

    def test_all_four_focus_areas_present(self) -> None:
        report = build_genai_csa_profile(_report(), present_evidence=set())
        areas = {m.area for m in report.mappings if m.profile == "nist_genai"}
        assert areas == {a["id"] for a in NIST_GENAI_FOCUS_AREAS}
        assert len(areas) == 4


class TestCsaAgenticSubcategories:
    def test_subcategory_evidenced_from_present_evidence(self) -> None:
        # tool_authorization maps to the shipped tool-permission evidence.
        report = build_genai_csa_profile(_report(), present_evidence={"tool_permissions"})
        ta = next(m for m in report.mappings if m.area == "tool_authorization")
        assert ta.profile == "csa_agentic"
        assert ta.status is ProfileMappingStatus.evidenced

    def test_all_csa_subcategories_present(self) -> None:
        report = build_genai_csa_profile(_report(), present_evidence=set())
        subs = {m.area for m in report.mappings if m.profile == "csa_agentic"}
        assert subs == {s["id"] for s in CSA_AGENTIC_SUBCATEGORIES}


class TestDeclared:
    def test_declared_area_is_operator_asserted_without_backing(self) -> None:
        report = build_genai_csa_profile(
            _report(govern_score=0.9),
            present_evidence=set(),
            declared={"human_oversight"},
        )
        ho = next(m for m in report.mappings if m.area == "human_oversight")
        assert ho.status is ProfileMappingStatus.declared
        assert ho.provenance is EvidenceSource.operator_asserted


def test_report_references_the_base_rmf() -> None:
    report = build_genai_csa_profile(_report(govern_score=0.5), present_evidence=set())
    assert report.base_capsule_id == "cap-1"
    assert report.base_run_id == "run-1"
    assert report.evidenced_count == 0  # a bare score, with no metric behind it, evidences nothing


def test_a_bare_capsule_evidences_no_genai_area(tmp_path: Path) -> None:
    """Review compliance-privacy-11: GOVERN/MANAGE always carry default metrics (a 0.0
    "no signing", a 0.2 "unknown lifecycle"), so their score was never None and a
    capsule holding only `run_id:` read as evidencing governance, content provenance
    and incident disclosure."""
    from novafabric.compliance.export.nist_rmf import NISTAIRMFReporter

    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: r1\n")
    base = NISTAIRMFReporter().build_report(cap)
    assert base.govern_score is not None  # the default metrics are still reported...
    report = build_genai_csa_profile(base, present_evidence=set())
    statuses = {m.area: m.status for m in report.mappings if m.profile == "nist_genai"}
    assert set(statuses.values()) == {ProfileMappingStatus.not_evidenced}, statuses


def test_a_capsule_with_only_a_redaction_record_evidences_no_genai_area(
    tmp_path: Path,
) -> None:
    """One PII redaction entry is not evidence of content provenance or incident
    disclosure."""
    import json

    from novafabric.compliance.export.nist_rmf import NISTAIRMFReporter

    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: r1\n")
    (cap / "redaction-manifest.json").write_text(json.dumps({"entries": [
        {"field_path": "model_calls[0]", "detection_rule_id": "EMAIL"},
    ]}))
    base = NISTAIRMFReporter().build_report(cap)
    mg22 = next(m for m in base.metrics if m.metric_id == "MG-2.2")
    assert mg22.value == 1.0  # the record is read...
    report = build_genai_csa_profile(base, present_evidence=set())
    statuses = {m.area: m.status for m in report.mappings if m.profile == "nist_genai"}
    assert set(statuses.values()) == {ProfileMappingStatus.not_evidenced}, statuses
