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
"""NIST AI RMF 1.0 quantitative risk reporter (cap-009).

Derives quantitative risk assessments from capsule metadata, eval results,
and audit coverage, mapping to the four NIST AI RMF Core functions:
GOVERN, MAP, MEASURE, MANAGE.

Reference: NIST AI 100-1 (January 2023) — AI Risk Management Framework.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from novafabric._capsule_fs import (
    is_capsule_regular_file,
    read_capsule_member_or_none,
    read_required_capsule_member,
)
from novafabric._capsule_incomplete import (
    CAPTURE_INCOMPLETE_KEY,
    CAPTURE_INCOMPLETE_REASON,
    record_incomplete_reason,
)
from novafabric._capsule_manifest import CapsuleManifestError
from novafabric._safe_path import publish_text
from novafabric.capture.deployment_env import ENVIRONMENT_VALUE_PATTERN
from novafabric.compliance.capture_coverage import (
    NOT_CAPTURED_REASON,
    TOOL_PERMISSION_EVENTS_FILE,
    TOOL_PERMISSION_EVENTS_LEGACY_FILE,
)

from ._seal_guard import seal_is_valid_or_refuse, sealed_export

#: ``RMFMetric.measurement_method`` for evidence this version does not capture, or that
#: the capsule does not record.
NOT_CAPTURED_METHOD = "not_captured"

#: MG-4.1 score of each lifecycle stage a capsule's ``deployment_environment`` can name,
#: matched ignoring case. Any other recorded value ("test", "prod-eu") has no score.
_LIFECYCLE_STAGE_SCORES = {"production": 1.0, "staging": 0.8, "development": 0.5}

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

RiskCategory = Literal["bias", "robustness", "transparency", "privacy", "safety", "reliability"]
RMFFunction = Literal["GOVERN", "MAP", "MEASURE", "MANAGE"]


def _unit_score(value: Any) -> float | None:
    """*value* as a number from 0 to 1, else ``None`` (also for a boolean, NaN or Infinity)."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and 0.0 <= number <= 1.0 else None


class RMFMetric(BaseModel):
    """A single quantitative risk metric."""
    metric_id: str
    name: str
    rmf_function: RMFFunction
    risk_category: RiskCategory
    value: float | None = None
    unit: str = "score_0_1"
    confidence_interval: tuple[float, float] | None = None
    measurement_method: str = "capsule_derived"
    data_source: str = ""
    threshold: float | None = None
    compliant: bool | None = None
    notes: str = ""


class NISTRMFReport(BaseModel):
    """NIST AI RMF 1.0 quantitative risk assessment report."""
    capsule_id: str
    run_id: str
    asset_id: str | None = None
    schema_version: str = "1.0.0"
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # Scores per NIST RMF function (0.0 = lowest, 1.0 = highest maturity/coverage)
    govern_score: float | None = None
    map_score: float | None = None
    measure_score: float | None = None
    manage_score: float | None = None
    overall_score: float | None = None
    metrics: list[RMFMetric] = Field(default_factory=list)
    risk_level: Literal["low", "medium", "high", "critical"] = "medium"
    completeness: str = "partial"
    missing_evidence: list[str] = Field(default_factory=list)
    #: Evidence this version does not capture (L18) or the capsule does not record —
    #: unscored, and never counted in ``missing_evidence`` or as a non-compliant metric.
    not_captured_evidence: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Reporter
# ---------------------------------------------------------------------------

#: The ``missing_evidence`` entry of a report on an incomplete capsule.
CAPTURE_INCOMPLETE_MARK = f"capsule.yaml:{CAPTURE_INCOMPLETE_KEY}"


class NISTAIRMFReporter:
    """Generates a quantitative NIST AI RMF 1.0 report from a capsule directory.

    Derives metrics from:
    - ``capsule.yaml`` — provenance, model, tools, capture_level, deployment_environment
    - ``eval_result.json`` — performance and regression metrics
    - ``audit_coverage.json`` — policy audit coverage from ``nova audit``
    - ``.seal/`` — the NovaSeal seal, verified (GV-1.2)
    - ``redaction_manifest.json`` — PII handling

    A capsule whose ``.seal`` fails verification is refused with
    :class:`~novafabric.compliance.export._seal_guard.CapsuleSealInvalidError`.
    """

    # Thresholds for compliance determination.
    _THRESHOLDS: dict[str, float] = {
        "transparency_coverage": 0.7,
        "eval_coverage": 0.5,
        "privacy_redaction_rate": 0.9,
        "evidence_signing_rate": 1.0,
    }

    @sealed_export()
    def build_report(self, capsule_dir: Path) -> NISTRMFReport:
        """Build a NIST AI RMF quantitative report from *capsule_dir*.

        Raises:
            CapsuleSealInvalidError: the capsule carries a ``.seal`` that fails
                verification.
        """
        manifest = self._load_manifest(capsule_dir)
        from novafabric.registry.runs_cache import run_id_of  # noqa: PLC0415

        run_id = run_id_of(manifest, capsule_dir.name, absent="unknown")
        asset_id = manifest.get("asset_id")

        metrics: list[RMFMetric] = []
        missing: list[str] = []

        # --- GOVERN: Policies and accountability ---
        govern_metrics, gov_missing = self._score_govern(capsule_dir, manifest)
        metrics.extend(govern_metrics)
        missing.extend(gov_missing)

        # --- MAP: Risk identification ---
        map_metrics, map_missing = self._score_map(capsule_dir, manifest)
        metrics.extend(map_metrics)
        missing.extend(map_missing)

        # --- MEASURE: Quantitative assessment ---
        measure_metrics, meas_missing = self._score_measure(capsule_dir, manifest)
        metrics.extend(measure_metrics)
        missing.extend(meas_missing)

        # --- MANAGE: Risk treatment ---
        manage_metrics, mgmt_missing = self._score_manage(capsule_dir, manifest)
        metrics.extend(manage_metrics)
        missing.extend(mgmt_missing)

        incomplete = record_incomplete_reason(capsule_dir)
        if incomplete:
            # No pass verdict rests on a record with a hole in it; a failed one stays failed.
            metrics = [
                m.model_copy(update={"compliant": None, "notes": f"{m.notes}; {incomplete}"})
                if m.compliant
                else m
                for m in metrics
            ]
            stopped = incomplete == CAPTURE_INCOMPLETE_REASON
            missing.append(CAPTURE_INCOMPLETE_MARK if stopped else incomplete)

        # Aggregate function scores.
        def _avg(ms: list[RMFMetric]) -> float | None:
            # Only scores are averaged. A count has no upper bound, so one in the mean
            # rated a run with more personal data better.
            vals = [m.value for m in ms if m.unit == "score_0_1" and m.value is not None]
            return sum(vals) / len(vals) if vals else None

        govern_score = _avg(govern_metrics)
        map_score = _avg(map_metrics)
        measure_score = _avg(measure_metrics)
        manage_score = _avg(manage_metrics)

        all_scores = [
            s for s in [govern_score, map_score, measure_score, manage_score]
            if s is not None
        ]
        overall = sum(all_scores) / len(all_scores) if all_scores else None

        risk_level = self._derive_risk_level(
            overall,
            metrics,
            every_function_scored=not incomplete
            and None not in (map_score, measure_score, manage_score),
        )
        completeness = "complete" if not missing else "partial"

        return NISTRMFReport(
            capsule_id=str(capsule_dir.name),
            run_id=run_id,
            asset_id=asset_id,
            govern_score=govern_score,
            map_score=map_score,
            measure_score=measure_score,
            manage_score=manage_score,
            overall_score=overall,
            metrics=metrics,
            risk_level=risk_level,
            completeness=completeness,
            missing_evidence=missing,
            not_captured_evidence=[
                m.data_source for m in metrics if m.measurement_method == NOT_CAPTURED_METHOD
            ],
        )

    def export_json(
        self, report: NISTRMFReport, output_path: Path, *, chosen: bool = True
    ) -> Path:
        """Write the NIST AI RMF report to *output_path* as JSON.

        *chosen* is ``False`` for a name the caller made: nothing is written
        through a link or a hard link there.
        """
        from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

        check_export_target(output_path)
        text = json.dumps(report.model_dump(mode="json"), indent=2, default=str)
        return publish_text(output_path, text, chosen=chosen, parents=True)

    # ------------------------------------------------------------------
    # Scoring helpers per RMF function
    # ------------------------------------------------------------------

    def _score_govern(
        self, capsule_dir: Path, manifest: dict[str, Any]
    ) -> tuple[list[RMFMetric], list[str]]:
        metrics: list[RMFMetric] = []
        missing: list[str] = []

        # GV-1.1: Policy documentation present.
        audit_path = capsule_dir / "audit_coverage.json"
        if audit_path.exists():
            try:
                capsule_text = (
                    read_capsule_member_or_none(audit_path, operation="compliance export") or ""
                )
                data = json.loads(capsule_text)
                coverage = _unit_score(data.get("coverage_fraction"))
                if coverage is None:
                    raise ValueError("coverage_fraction is not a number from 0 to 1")
                metrics.append(
                    RMFMetric(
                        metric_id="GV-1.1",
                        name="Policy Coverage",
                        rmf_function="GOVERN",
                        risk_category="transparency",
                        value=coverage,
                        measurement_method="audit_coverage_json",
                        data_source="audit_coverage.json",
                        threshold=self._THRESHOLDS["transparency_coverage"],
                        compliant=coverage >= self._THRESHOLDS["transparency_coverage"],
                    )
                )
            except Exception:
                missing.append("audit_coverage.json:coverage_fraction")
        else:
            missing.append("audit_coverage.json")

        # GV-1.2: Evidence signed. Scored from the capsule's NovaSeal seal, verified
        # here — never from a file's presence. The metric used to read 1.0, compliant,
        # for any file named evidence_bundle.json (an empty "{}" or a directory
        # included), which NovaFabric never writes into a capsule and whose signature
        # nothing checked. A seal that fails verification raises
        # CapsuleSealInvalidError: the capsule changed after it was sealed, so no
        # report is built from it.
        signed = 1.0 if seal_is_valid_or_refuse(capsule_dir) else 0.0
        if not signed:
            missing.append(".seal")
        metrics.append(
            RMFMetric(
                metric_id="GV-1.2",
                name="Evidence Signing",
                rmf_function="GOVERN",
                risk_category="transparency",
                value=signed,
                measurement_method="seal_verified",
                data_source=".seal",
                threshold=self._THRESHOLDS["evidence_signing_rate"],
                compliant=signed >= self._THRESHOLDS["evidence_signing_rate"],
                notes=(
                    "the capsule's seal verifies against the bytes it names"
                    if signed
                    else "the capsule carries no seal"
                ),
            )
        )

        return metrics, missing

    def _score_map(
        self, capsule_dir: Path, manifest: dict[str, Any]
    ) -> tuple[list[RMFMetric], list[str]]:
        metrics: list[RMFMetric] = []
        missing: list[str] = []

        # MP-2.1: Tool permission events captured.
        # The capture pipeline writes the hyphenated name; accept the legacy
        # underscore form too for older capsules.
        # L18: no NovaFabric producer writes this stream, so its absence is
        # "not captured by this version" — unscored, never non-compliant.
        # data_source names the file actually found: it used to cite the hyphenated
        # name even when only the legacy file was present.
        tool_events_file = next(
            (
                name
                for name in (TOOL_PERMISSION_EVENTS_FILE, TOOL_PERMISSION_EVENTS_LEGACY_FILE)
                # An empty stream records no permission decision.
                if is_capsule_regular_file(capsule_dir, name)
                and (read_capsule_member_or_none(
                    capsule_dir / name, operation="compliance export"
                ) or "").strip()
            ),
            None,
        )
        if tool_events_file is not None:
            metrics.append(
                RMFMetric(
                    metric_id="MP-2.1",
                    name="Tool Permission Observability",
                    rmf_function="MAP",
                    risk_category="safety",
                    value=1.0,
                    measurement_method="file_presence",
                    data_source=tool_events_file,
                    threshold=0.5,
                    compliant=True,
                )
            )
        else:
            metrics.append(
                RMFMetric(
                    metric_id="MP-2.1",
                    name="Tool Permission Observability",
                    rmf_function="MAP",
                    risk_category="safety",
                    value=None,
                    measurement_method=NOT_CAPTURED_METHOD,
                    data_source=TOOL_PERMISSION_EVENTS_FILE,
                    threshold=0.5,
                    compliant=None,
                    notes=NOT_CAPTURED_REASON,
                )
            )

        # MP-2.2: Capture level adequacy.  Read where the evidence completeness
        # assertion reads it; a capture that records no level is not "standard".
        capture = manifest.get("capture")
        metadata = manifest.get("metadata")
        recorded = (
            (capture.get("level") if isinstance(capture, dict) else None)
            or manifest.get("capture_level")
            or (metadata.get("capture_level") if isinstance(metadata, dict) else None)
        )
        capture_level = str(recorded) if recorded else None
        level_score = (
            None
            if capture_level is None
            else {"forensic": 1.0, "standard": 0.7, "minimal": 0.3}.get(capture_level, 0.5)
        )
        metrics.append(
            RMFMetric(
                metric_id="MP-2.2",
                name="Capture Level Adequacy",
                rmf_function="MAP",
                risk_category="reliability",
                value=level_score,
                unit="score_0_1",
                measurement_method=(
                    "capsule_derived" if capture_level else NOT_CAPTURED_METHOD
                ),
                data_source="capsule.yaml:capture_level",
                notes=(
                    f"capture_level={capture_level}"
                    if capture_level
                    else "the capsule does not record its capture level"
                ),
            )
        )

        return metrics, missing

    def _score_measure(
        self, capsule_dir: Path, manifest: dict[str, Any]
    ) -> tuple[list[RMFMetric], list[str]]:
        metrics: list[RMFMetric] = []
        missing: list[str] = []

        eval_path = capsule_dir / "eval_result.json"
        if eval_path.exists():
            try:
                capsule_text = (
                    read_capsule_member_or_none(eval_path, operation="compliance export") or ""
                )
                data = json.loads(capsule_text)
                eval_metrics = data.get("metrics", [])
                if eval_metrics:
                    # Normalise first numeric metric as primary performance score.
                    first_val = None
                    for m in eval_metrics:
                        if m.get("value") is not None:
                            try:
                                float(m["value"])
                            except (TypeError, ValueError):
                                continue
                            first_val = _unit_score(m["value"])
                            break
                    # A count, a percentage or Infinity is not a score against a 0-1
                    # threshold: it is a gap, never a pass.
                    if first_val is None:
                        missing.append("eval_result.json:no_score_from_0_to_1")
                    metrics.append(
                        RMFMetric(
                            metric_id="MS-2.5",
                            name="Eval Performance Score",
                            rmf_function="MEASURE",
                            risk_category="robustness",
                            value=first_val,
                            measurement_method="eval_result_json",
                            data_source="eval_result.json",
                            threshold=self._THRESHOLDS["eval_coverage"],
                            compliant=(
                                None
                                if first_val is None
                                else first_val >= self._THRESHOLDS["eval_coverage"]
                            ),
                            notes=f"derived from {len(eval_metrics)} eval metrics",
                        )
                    )
                else:
                    missing.append("eval_result.json:metrics")
            except Exception:
                missing.append("eval_result.json:parse_error")
        else:
            missing.append("eval_result.json")

        # MS-2.6: Regression detection evidence.
        regression_path = capsule_dir / "regression_report.json"
        if regression_path.exists():
            try:
                capsule_text = (
                    read_capsule_member_or_none(regression_path, operation="compliance export")
                    or ""
                )
                data = json.loads(capsule_text)
                reg_detected = data.get("regression_detected")
                # null, 0 or "" used to read as "no regression".
                if not isinstance(reg_detected, bool):
                    raise ValueError("regression_detected is not true or false")
                # Runs that cannot be compared show neither a regression nor its absence.
                if data.get("comparable") is False and not reg_detected:
                    missing.append("regression_report.json:not_comparable")
                else:
                    metrics.append(
                        RMFMetric(
                            metric_id="MS-2.6",
                            name="Regression Detection",
                            rmf_function="MEASURE",
                            risk_category="reliability",
                            value=0.0 if reg_detected else 1.0,
                            measurement_method="regression_report_json",
                            data_source="regression_report.json",
                            threshold=1.0,
                            compliant=not reg_detected,
                            notes="0.0 = regression detected; 1.0 = no regression",
                        )
                    )
            except Exception:
                # A report that is present but unreadable is a gap, as for every
                # other source here. It used to vanish without a trace, so a
                # capsule whose regression report was corrupt could still read
                # completeness "complete".
                missing.append("regression_report.json:parse_error")

        return metrics, missing

    def _score_manage(
        self, capsule_dir: Path, manifest: dict[str, Any]
    ) -> tuple[list[RMFMetric], list[str]]:
        metrics: list[RMFMetric] = []
        missing: list[str] = []

        # MG-2.2: PII redaction evidence present.
        # Capture writes the hyphenated RedactionManifest (entries[]); accept the
        # legacy underscore filename and legacy {redacted_items[]} shape too.
        redaction_path = capsule_dir / "redaction-manifest.json"
        if not redaction_path.exists():
            redaction_path = capsule_dir / "redaction_manifest.json"
        if redaction_path.exists():
            try:
                capsule_text = (
                    read_capsule_member_or_none(redaction_path, operation="compliance export") or ""
                )
                data = json.loads(capsule_text)
                entries = data.get("entries", data.get("redacted_items", []))
                # A count, not a rate (review compliance-privacy-11): nothing records
                # how much PII was *detected*, so "1.0, compliant" from one entry
                # said nothing about what went unredacted. No threshold, no verdict.
                metrics.append(
                    RMFMetric(
                        metric_id="MG-2.2",
                        name="PII Redaction Records",
                        rmf_function="MANAGE",
                        risk_category="privacy",
                        value=float(len(entries)),
                        unit="count",
                        measurement_method="redaction_manifest_json",
                        data_source="redaction-manifest.json",
                        notes=(
                            "count of redaction records, in no score; "
                            "no detection denominator is recorded"
                        ),
                    )
                )
            except Exception:
                missing.append("redaction-manifest.json:parse_error")
        else:
            missing.append("redaction-manifest.json")

        # MG-4.1: the recorded lifecycle stage. ``deployment_environment`` is the only
        # field that records one; ``status`` is how the run ended, never a stage.
        stage = manifest.get("deployment_environment")
        stage_score = None
        if isinstance(stage, str) and ENVIRONMENT_VALUE_PATTERN.match(stage):
            stage_score = _LIFECYCLE_STAGE_SCORES.get(stage.lower())
            method = "capsule_derived"
            notes = f"deployment_environment={stage}"
            if stage_score is None:
                notes += "; only production, staging and development are scored"
        else:
            method = NOT_CAPTURED_METHOD
            notes = "the capsule records no valid deployment_environment"
        metrics.append(
            RMFMetric(
                metric_id="MG-4.1",
                name="Lifecycle Management Score",
                rmf_function="MANAGE",
                risk_category="reliability",
                value=stage_score,
                measurement_method=method,
                data_source="capsule.yaml:deployment_environment",
                notes=notes,
            )
        )

        return metrics, missing

    def _derive_risk_level(
        self,
        overall: float | None,
        metrics: list[RMFMetric],
        *,
        every_function_scored: bool,
    ) -> Literal["low", "medium", "high", "critical"]:
        if overall is None:
            return "high"
        non_compliant = sum(
            1 for m in metrics if m.compliant is False
        )
        # The average skips a function with no evidence, so without this a run
        # that was never evaluated, or records no lifecycle stage, rates "low" on
        # what is left. GOVERN is always scored.
        if overall >= 0.8 and non_compliant == 0 and every_function_scored:
            return "low"
        if overall >= 0.6 and non_compliant <= 1:
            return "medium"
        if overall >= 0.4:
            return "high"
        return "critical"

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

        manifest = _bounded_yaml.safe_load(text) or {}
        if not isinstance(manifest, dict):
            raise CapsuleManifestError("capsule.yaml is not a mapping", rel="capsule.yaml")
        return manifest
