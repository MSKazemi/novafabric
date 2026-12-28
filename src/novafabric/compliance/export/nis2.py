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
"""NIS2 incident report exporter (cap-005).

Implements the three NIS2 reporting phases per Directive (EU) 2022/2555:
  Phase 1 — Initial notification (Art. 23(3)): within 24 h of detection.
  Phase 2 — Detailed report (Art. 23(4)): within 72 h.
  Phase 3 — Final report (Art. 23(5)): within 1 month.

Fields requiring cap-006 (cross-session lineage) are explicitly marked
``missing`` with reason ``requires_cap_006_cross_session_lineage``.

When an incident was first detected is the operator's statement. A capsule
records when a run started, which is not that, so the field is never read
from it.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric import _bounded_yaml
from novafabric._capsule_fs import read_capsule_member_or_none, read_required_capsule_member
from novafabric._lines import split_lines
from novafabric.compliance.capture_coverage import (
    TOOL_PERMISSION_EVENTS_FILE,
    TOOL_PERMISSION_EVENTS_LEGACY_FILE,
)
from novafabric.trust.novaseal.capsule_verify import seal_predates_file_digests

from ._seal_guard import (
    ReportSeal,
    partial_if_capture_incomplete,
    report_view,
    unverifiable_before_file_digests,
)
from .models import (
    COMPLETENESS_COMPLETE,
    COMPLETENESS_MISSING,
    COMPLETENESS_PARTIAL,
    CompletenessSummaryEntry,
    NIS2IncidentReport,
)
from .provenance import EvidenceSource, EvidenceSourceRef, build_capsule_ref, mark

# Fields that cannot be populated until cap-006 is available.
_CAP006_BLOCKED_FIELDS = {"initial_root_cause_path", "final_root_cause"}
_CAP006_REASON = "requires_cap_006_cross_session_lineage"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_detected_at(value: str) -> str:
    """Validate an operator's detection time and return it in UTC.

    Raises ``ValueError`` unless *value* is an ISO 8601 date and time with a UTC
    offset: the reporting periods run from this instant, so a missing zone is
    never guessed.
    """
    example = "2026-06-12T10:00:00+02:00 or 2026-06-12T08:00:00Z"
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"the detection time must be an ISO 8601 date and time, such as {example}"
        ) from exc
    if parsed.tzinfo is None:
        raise ValueError(f"the detection time needs a UTC offset, such as {example}")
    try:
        return parsed.astimezone(timezone.utc).isoformat()
    except OverflowError as exc:  # year 1 or 9999 shifted past the range
        raise ValueError("the detection time is out of range") from exc


def _read_tool_permission_events(
    capsule_dir: Path,
) -> tuple[list[dict[str, Any]], int, int]:
    """Load tool_permission_event records from the capsule directory.

    Reads :data:`TOOL_PERMISSION_EVENTS_FILE` and the older underscore spelling
    :data:`TOOL_PERMISSION_EVENTS_LEGACY_FILE`, which other exporters already accept;
    reading only the first silently dropped every denial an older capsule recorded.

    Returns ``(events, unreadable, legacy)``: *unreadable* counts the non-blank lines
    that are not a JSON object (skipped, but counted, so the report can say its
    denied-action list may be incomplete); *legacy* counts the events read from the
    legacy file, which the capsule reference does not digest.
    """
    events: list[dict[str, Any]] = []
    unreadable = 0
    legacy = 0
    for name in (TOOL_PERMISSION_EVENTS_FILE, TOOL_PERMISSION_EVENTS_LEGACY_FILE):
        events_path = capsule_dir / name
        if not events_path.exists():
            continue
        capsule_text = (
            read_capsule_member_or_none(events_path, operation="compliance export") or ""
        )
        for line in split_lines(capsule_text):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                unreadable += 1
                continue
            if isinstance(record, dict):
                events.append(record)
                if name == TOOL_PERMISSION_EVENTS_LEGACY_FILE:
                    legacy += 1
            else:  # a JSON list/string/number is no event (and crashed ``.get`` before)
                unreadable += 1
    return events, unreadable, legacy


def _denied_actions(events: list[dict[str, Any]]) -> list[str]:
    """Extract human-readable summaries of denied tool calls."""
    actions: list[str] = []
    for ev in events:
        if ev.get("decision") == "denied":
            tool = ev.get("tool_name", "unknown_tool")
            policy = ev.get("policy_id", "unknown_policy")
            ts = ev.get("capsule_timestamp_utc", "")
            actions.append(
                f"DENIED tool={tool} policy={policy} at={ts}"
            )
    return actions


def _entry(
    *,
    field_name: str,
    status: str,
    reason: str,
    capsule_derived: set[str],
    capsule_ref: EvidenceSourceRef | None,
    unverifiable: bool = False,
) -> CompletenessSummaryEntry:
    """Build a provenance-marked completeness entry (ADR-0197).

    * cap-006-blocked (``unverifiable=True``) → ``unverifiable`` (I-2: attempted
      and could not complete, never downgraded to an assertion);
    * genuinely capsule-derived and present → ``capsule_verified`` with a
      re-performable ref (I-3);
    * everything else → ``operator_asserted`` (I-1).
    """
    if unverifiable:
        source, ref = mark(EvidenceSource.unverifiable)
    elif field_name in capsule_derived and capsule_ref is not None:
        source, ref = mark(EvidenceSource.capsule_verified, ref=capsule_ref)
    else:
        source, ref = mark(EvidenceSource.operator_asserted)
    return CompletenessSummaryEntry(
        field_name=field_name,
        status=status,
        reason=reason,
        evidence_source=source,
        evidence_ref=ref,
    )


def _demote_on_broken_seal(
    entries: list[CompletenessSummaryEntry], seal: ReportSeal
) -> list[CompletenessSummaryEntry]:
    """``capsule_verified`` only when the seal holds (owner decision A52).

    A broken seal turns every ``capsule_verified`` entry into ``unverifiable``
    (no ref) and names the reason: the value was read from bytes the seal
    contradicts. A never-sealed capsule keeps its labels.
    """
    if not seal.broken:
        return entries
    demoted: list[CompletenessSummaryEntry] = []
    for entry in entries:
        if entry.evidence_source is EvidenceSource.capsule_verified:
            entry = entry.model_copy(
                update={
                    "evidence_source": EvidenceSource.unverifiable,
                    "evidence_ref": None,
                    "reason": (
                        f"{entry.reason}; the capsule's .seal failed verification "
                        f"(reason: {seal.reason}), so this value is not capsule_verified"
                    ),
                }
            )
        demoted.append(entry)
    return demoted


def _build_completeness(
    phase: int,
    report: dict[str, Any],
    cap006_available: bool,
    capsule_derived: set[str],
    capsule_ref: EvidenceSourceRef | None,
    unreadable_events: int = 0,
    legacy_events: int = 0,
    unverified: frozenset[str] = frozenset(),
) -> list[CompletenessSummaryEntry]:
    """Build the provenance-marked completeness summary for the report.

    *unreadable_events* > 0 makes ``actions_taken`` ``partial`` / ``unverifiable``:
    the capsule's event stream was read but not all of it could be, so a denied
    action may be missing from the list (ADR-0197 I-2). *legacy_events* > 0 makes a
    capsule-derived ``actions_taken`` ``unverifiable``: the legacy file is outside
    the capsule reference's digest. A present field named in *unverified* was read
    from bytes the seal does not vouch for, and its wording says so.
    """
    entries: list[CompletenessSummaryEntry] = []

    def _present(name: str) -> str:
        return "present but not verified" if name in unverified else "present"

    # Phase 1 fields (always required)
    p1_fields = [
        "incident_id",
        "first_detection_timestamp",
        "preliminary_classification",
        "preliminary_severity_indicator",
        "cross_border_dimensions_flag",
    ]
    for f in p1_fields:
        val = report.get(f)
        status = COMPLETENESS_COMPLETE if val is not None else COMPLETENESS_MISSING
        present_str = _present(f) if status == COMPLETENESS_COMPLETE else "missing"
        if f == "first_detection_timestamp":
            present_str += (
                " (operator-supplied)"
                if status == COMPLETENESS_COMPLETE
                else "; only the operator can supply it (--detected-at)"
            )
        entries.append(_entry(
            field_name=f,
            status=status,
            reason=f"Phase 1 required field — {present_str}",
            capsule_derived=capsule_derived,
            capsule_ref=capsule_ref,
        ))

    if phase >= 2:
        p2_fields = [
            "initial_root_cause_path",
            "initial_scope_estimate",
            "affected_systems_list",
            "actions_taken",
        ]
        for f in p2_fields:
            val = report.get(f)
            if f in _CAP006_BLOCKED_FIELDS and not cap006_available:
                entries.append(_entry(
                    field_name=f,
                    status=COMPLETENESS_MISSING,
                    reason=_CAP006_REASON,
                    capsule_derived=capsule_derived,
                    capsule_ref=capsule_ref,
                    unverifiable=True,
                ))
            elif f == "actions_taken" and unreadable_events:
                entries.append(_entry(
                    field_name=f,
                    status=COMPLETENESS_PARTIAL,
                    reason=(
                        f"{unreadable_events} line(s) of the tool-permission event file(s) "
                        "are not JSON objects; denied actions on them are not listed"
                    ),
                    capsule_derived=capsule_derived,
                    capsule_ref=capsule_ref,
                    unverifiable=True,
                ))
            elif f == "actions_taken" and legacy_events and f in capsule_derived:
                # The capsule reference digests only the hyphenated stream, so a value
                # read from the legacy file has no re-performable ref (I-3).
                entries.append(_entry(
                    field_name=f,
                    status=COMPLETENESS_COMPLETE,
                    reason=(
                        f"{legacy_events} event(s) read from the legacy "
                        f"{TOOL_PERMISSION_EVENTS_LEGACY_FILE}, which the capsule reference "
                        "does not digest"
                    ),
                    capsule_derived=capsule_derived,
                    capsule_ref=capsule_ref,
                    unverifiable=True,
                ))
            elif val is not None:
                entries.append(_entry(
                    field_name=f,
                    status=COMPLETENESS_COMPLETE,
                    reason=f"Phase 2 field {_present(f)}",
                    capsule_derived=capsule_derived,
                    capsule_ref=capsule_ref,
                ))
            else:
                entries.append(_entry(
                    field_name=f,
                    status=COMPLETENESS_PARTIAL,
                    reason="Phase 2 optional field not populated",
                    capsule_derived=capsule_derived,
                    capsule_ref=capsule_ref,
                ))

    if phase >= 3:
        p3_fields = [
            "final_root_cause",
            "cross_border_impact_assessment",
            "lessons_learned",
        ]
        for f in p3_fields:
            if f in _CAP006_BLOCKED_FIELDS and not cap006_available:
                entries.append(_entry(
                    field_name=f,
                    status=COMPLETENESS_MISSING,
                    reason=_CAP006_REASON,
                    capsule_derived=capsule_derived,
                    capsule_ref=capsule_ref,
                    unverifiable=True,
                ))
            else:
                val = report.get(f)
                status = COMPLETENESS_COMPLETE if val else COMPLETENESS_PARTIAL
                present_str = "present" if status == COMPLETENESS_COMPLETE else "missing"
                entries.append(_entry(
                    field_name=f,
                    status=status,
                    reason=f"Phase 3 field — {present_str}",
                    capsule_derived=capsule_derived,
                    capsule_ref=capsule_ref,
                ))

    return entries


class NIS2Exporter:
    """Builds an :class:`NIS2IncidentReport` from a capsule directory.

    Phase 1 (within 24 h): the operator's own statements about the incident.
    Phase 2 (within 72 h): adds scope and action detail from tool_permission_events.
    Phase 3 (within 1 month): adds final root cause and lessons learned.

    Fields requiring cross-session lineage (cap-006) are explicitly marked
    ``missing`` with reason ``requires_cap_006_cross_session_lineage``.
    """

    def __init__(self, cap006_available: bool = False) -> None:
        """
        Args:
            cap006_available: Set to ``True`` once cap-006 (cross-session lineage)
                              is shipped.  Currently always ``False``.
        """
        self._cap006_available = cap006_available

    def build_nis2_report(
        self,
        incident_id: str,
        capsule_dir: Path,
        phase: int = 1,
        operator_inputs: dict[str, Any] | None = None,
    ) -> NIS2IncidentReport:
        """Build an :class:`NIS2IncidentReport` from capsule data.

        Args:
            incident_id: Operator-assigned incident identifier.
            capsule_dir: Path to the run capsule directory.
            phase: NIS2 reporting phase (1, 2, or 3).
            operator_inputs: Optional dict of operator-supplied field values
                             (e.g. ``{"preliminary_classification": "unauthorized_tool_use"}``).
                             ``first_detection_timestamp`` is taken from here only;
                             see :func:`parse_detected_at`.

        Returns:
            A :class:`NIS2IncidentReport` with completeness_summary populated.
        """
        if phase not in (1, 2, 3):
            raise ValueError(f"phase must be 1, 2, or 3 — got {phase}")

        with report_view(capsule_dir) as (view, seal):
            return self._build(incident_id, view, phase, operator_inputs, seal)

    def _build(
        self,
        incident_id: str,
        capsule_dir: Path,
        phase: int,
        operator_inputs: dict[str, Any] | None,
        seal: ReportSeal,
    ) -> NIS2IncidentReport:
        self._load_manifest(capsule_dir)  # refuses a manifest that cannot be read
        events, unreadable_events, legacy_events = _read_tool_permission_events(capsule_dir)
        op = operator_inputs or {}

        generated_at = _now()
        capsule_ref = build_capsule_ref(capsule_dir, generated_at)
        # Track which field values genuinely originate from the capsule so only
        # those are marked capsule_verified (ADR-0197 I-1/I-4).
        capsule_derived: set[str] = set()

        # Phase 1 fields
        # Review compliance-privacy-14: never a fabricated value. What the operator
        # did not supply stays None and is reported missing — "medium severity, no
        # cross-border impact" is a regulatory statement, and so is a detection time.
        detected_at = op.get("first_detection_timestamp")
        first_detection = None if detected_at is None else parse_detected_at(detected_at)
        classification = op.get("preliminary_classification")
        severity = op.get("preliminary_severity_indicator")
        raw_cross_border = op.get("cross_border_dimensions_flag")
        cross_border = None if raw_cross_border is None else bool(raw_cross_border)

        # Phase 2 fields
        root_cause_path: list[str] | None = None  # cap-006 required
        scope_estimate: str | None = None
        affected_systems: list[str] | None = None
        actions_taken: list[str] | None = None

        if phase >= 2:
            scope_estimate = op.get("initial_scope_estimate")
            affected_systems = op.get("affected_systems_list")
            denied = _denied_actions(events)
            if denied:
                actions_taken = denied
                capsule_derived.add("actions_taken")  # from capsule events
            elif op.get("actions_taken"):
                actions_taken = op["actions_taken"]

        # Phase 3 fields
        final_root_cause: str | None = None  # cap-006 required
        cross_border_impact: str | None = None
        lessons_learned: str | None = None

        if phase >= 3:
            cross_border_impact = op.get("cross_border_impact_assessment")
            lessons_learned = op.get("lessons_learned")

        # Build partial dict for completeness assessment
        report_dict: dict[str, Any] = {
            "incident_id": incident_id,
            "first_detection_timestamp": first_detection,
            "preliminary_classification": classification,
            "preliminary_severity_indicator": severity,
            "cross_border_dimensions_flag": cross_border,
            "initial_root_cause_path": root_cause_path,
            "initial_scope_estimate": scope_estimate,
            "affected_systems_list": affected_systems,
            "actions_taken": actions_taken,
            "final_root_cause": final_root_cause,
            "cross_border_impact_assessment": cross_border_impact,
            "lessons_learned": lessons_learned,
        }

        # Which capsule-read values the seal does not vouch for: all of them over a
        # broken seal; under a seal older than per-file digests, the event files'.
        unverified: set[str] = set()
        if seal.broken:
            unverified = capsule_derived
        elif seal_predates_file_digests(capsule_dir):
            unverified = capsule_derived & {"actions_taken"}

        completeness = _build_completeness(
            phase,
            report_dict,
            self._cap006_available,
            capsule_derived,
            capsule_ref,
            unreadable_events,
            legacy_events,
            frozenset(unverified),
        )
        completeness = _demote_on_broken_seal(completeness, seal)
        # actions_taken comes from the event files, not from capsule.yaml.
        completeness = unverifiable_before_file_digests(
            completeness, capsule_dir, ("actions_taken",)
        )
        completeness = partial_if_capture_incomplete(completeness, capsule_dir)

        return NIS2IncidentReport(
            seal_status=seal.status,
            seal_reason=seal.reason,
            incident_id=incident_id,
            first_detection_timestamp=first_detection,
            preliminary_classification=classification,
            preliminary_severity_indicator=severity,
            cross_border_dimensions_flag=cross_border,
            initial_root_cause_path=root_cause_path,
            initial_scope_estimate=scope_estimate,
            affected_systems_list=affected_systems,
            actions_taken=actions_taken,
            final_root_cause=final_root_cause,
            cross_border_impact_assessment=cross_border_impact,
            lessons_learned=lessons_learned,
            completeness_summary=completeness,
            generated_at=generated_at,
            report_phase=phase,
        )

    def _load_manifest(self, capsule_dir: Path) -> dict[str, Any]:
        # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError.
        text = read_required_capsule_member(
            capsule_dir / "capsule.yaml", operation="compliance export"
        )
        data = _bounded_yaml.safe_load(text) if text is not None else None
        return data if isinstance(data, dict) else {}
