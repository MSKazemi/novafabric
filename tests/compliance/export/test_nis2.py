# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Tests for NIS2Exporter (cap-005 Phase 1)."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance.export.models import (
    COMPLETENESS_COMPLETE,
    COMPLETENESS_MISSING,
    COMPLETENESS_PARTIAL,
    NIS2IncidentReport,
)
from novafabric.compliance.export.nis2 import NIS2Exporter
from novafabric.compliance.export.provenance import EvidenceSource, validate_marked

from .test_seal_invalid_is_refused import _damage, _sealed_capsule


class TestNIS2EvidenceSource:
    """ADR-0197: every NIS2 field-group must be honestly provenance-marked."""

    def test_every_entry_is_marked(self, minimal_capsule_dir: Path) -> None:
        # I-1: no silent provenance.
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=3)
        assert report.completeness_summary
        for entry in report.completeness_summary:
            assert entry.evidence_source is not None, entry.field_name

    def test_document_validates(self, minimal_capsule_dir: Path) -> None:
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=3)
        validate_marked(report.completeness_summary)  # must not raise

    def test_cap006_blocked_is_unverifiable_not_asserted(
        self, minimal_capsule_dir: Path
    ) -> None:
        # I-2: an attempted-and-failed verification is 'unverifiable', never
        # downgraded to 'operator_asserted'.
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=3)
        cap006 = [
            e for e in report.completeness_summary if "cap_006" in e.reason
        ]
        assert cap006
        for entry in cap006:
            assert entry.evidence_source is EvidenceSource.unverifiable

    def test_capsule_verified_entries_carry_ref(
        self, minimal_capsule_dir: Path
    ) -> None:
        # I-3: capsule_verified must be re-performable.
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=2)
        for entry in report.completeness_summary:
            if entry.evidence_source is EvidenceSource.capsule_verified:
                assert entry.evidence_ref is not None
                assert entry.evidence_ref.content_digest.startswith("sha256:")


class TestNIS2Exporter:
    def test_phase1_basic_fields(self, minimal_capsule_dir: Path) -> None:
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report(
            incident_id="INC-2024-001",
            capsule_dir=minimal_capsule_dir,
            phase=1,
        )
        assert report.incident_id == "INC-2024-001"
        # The capsule's created_at is when the run started, not a detection.
        assert report.first_detection_timestamp is None
        # Review compliance-privacy-14: no operator input -> no fabricated values.
        assert report.preliminary_classification is None
        assert report.preliminary_severity_indicator is None
        assert report.cross_border_dimensions_flag is None
        by_field = {e.field_name: e for e in report.completeness_summary}
        for field in ("first_detection_timestamp", "preliminary_classification",
                      "preliminary_severity_indicator", "cross_border_dimensions_flag"):
            assert by_field[field].status == COMPLETENESS_MISSING, field

    def test_completeness_summary_present(self, minimal_capsule_dir: Path) -> None:
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=1)
        assert len(report.completeness_summary) > 0

    def test_cap006_fields_marked_missing(self, minimal_capsule_dir: Path) -> None:
        """Fields requiring cap-006 must be marked missing with correct reason."""
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=3)
        cap006_entries = [
            e for e in report.completeness_summary
            if e.status == COMPLETENESS_MISSING
            and "cap_006" in e.reason
        ]
        assert len(cap006_entries) >= 1, (
            "Expected ≥1 cap-006-blocked fields in completeness_summary"
        )

    def test_cap006_reason_string(self, minimal_capsule_dir: Path) -> None:
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=2)
        cap006_missing = [
            e for e in report.completeness_summary
            if e.reason == "requires_cap_006_cross_session_lineage"
        ]
        assert len(cap006_missing) >= 1

    def test_phase1_p2_p3_fields_none(self, minimal_capsule_dir: Path) -> None:
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=1)
        assert report.initial_root_cause_path is None
        assert report.final_root_cause is None
        assert report.lessons_learned is None

    def test_phase2_includes_p1_fields(self, minimal_capsule_dir: Path) -> None:
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=2)
        assert report.incident_id == "INC-001"
        assert report.report_phase == 2

    def test_phase3_completeness_summary_has_p3_entries(
        self, minimal_capsule_dir: Path
    ) -> None:
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=3)
        p3_fields = {"final_root_cause", "cross_border_impact_assessment", "lessons_learned"}
        entry_names = {e.field_name for e in report.completeness_summary}
        assert p3_fields.issubset(entry_names), (
            f"Phase 3 fields missing from completeness_summary: "
            f"{p3_fields - entry_names}"
        )

    def test_operator_inputs_used(self, minimal_capsule_dir: Path) -> None:
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report(
            "INC-002",
            minimal_capsule_dir,
            phase=1,
            operator_inputs={
                "preliminary_classification": "unauthorized_tool_use",
                "preliminary_severity_indicator": "high",
                "cross_border_dimensions_flag": True,
            },
        )
        assert report.preliminary_classification == "unauthorized_tool_use"
        assert report.preliminary_severity_indicator == "high"
        assert report.cross_border_dimensions_flag is True

    def test_detection_time_is_the_operators(self, minimal_capsule_dir: Path) -> None:
        report = NIS2Exporter().build_nis2_report(
            "INC-004",
            minimal_capsule_dir,
            operator_inputs={"first_detection_timestamp": "2024-01-02T11:30:00+02:00"},
        )
        assert report.first_detection_timestamp == "2024-01-02T09:30:00+00:00"
        entry = {e.field_name: e for e in report.completeness_summary}[
            "first_detection_timestamp"
        ]
        assert entry.status == COMPLETENESS_COMPLETE
        assert entry.evidence_source is EvidenceSource.operator_asserted
        assert entry.evidence_ref is None
        assert entry.reason == "Phase 1 required field — present (operator-supplied)"

    @pytest.mark.parametrize(
        "value", ["", "yesterday", "2024-01-02", "2024-01-02T11:30:00", 1704187800]
    )
    def test_a_detection_time_without_a_zone_or_shape_is_refused(
        self, value: object, minimal_capsule_dir: Path
    ) -> None:
        with pytest.raises(ValueError, match="detection time"):
            NIS2Exporter().build_nis2_report(
                "INC-005",
                minimal_capsule_dir,
                operator_inputs={"first_detection_timestamp": value},
            )

    def test_invalid_phase_raises(self, minimal_capsule_dir: Path) -> None:
        exporter = NIS2Exporter()
        with pytest.raises(ValueError, match="phase must be"):
            exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=4)

    def test_json_roundtrip(self, minimal_capsule_dir: Path) -> None:
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-001", minimal_capsule_dir, phase=1)
        restored = NIS2IncidentReport.model_validate_json(report.model_dump_json())
        assert restored.incident_id == report.incident_id

    def test_actions_taken_from_tool_permission_events(
        self, tmp_path: Path
    ) -> None:
        """Denied tool_permission_events should populate actions_taken."""
        import json

        import yaml
        capsule_dir = tmp_path / "cap"
        capsule_dir.mkdir()
        manifest = {
            "schema_version": "0.1.0",
            "run_id": "CAP-INCIDENT",
            "created_at": "2024-01-01T00:00:00Z",
            "finished_at": "2024-01-01T00:00:05Z",
            "status": "failure",
            "command": ["python", "agent.py"],
            "exit_code": 1,
        }
        (capsule_dir / "capsule.yaml").write_text(yaml.dump(manifest))
        # Write a denied tool permission event
        event = {
            "entity_type": "tool_permission_event",
            "capsule_id": "CAP-INCIDENT",
            "event_id": "00000000-0000-0000-0000-000000000001",
            "tool_name": "rm",
            "tool_id": "tool:rm:v1",
            "policy_id": "policy/safety.rego",
            "permission_level": "filesystem",
            "decision": "denied",
            "authorising_identity": "user:alice",
            "human_approval_required": False,
            "human_approval_obtained": None,
            "approval_principal": None,
            "decision_latency_ms": 2,
            "capsule_timestamp_utc": "2024-01-01T00:00:01Z",
        }
        (capsule_dir / "tool-permission-events.jsonl").write_text(
            json.dumps(event) + "\n"
        )
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-003", capsule_dir, phase=2)
        assert report.actions_taken is not None
        assert len(report.actions_taken) >= 1
        assert "DENIED" in report.actions_taken[0]
        assert "rm" in report.actions_taken[0]

    def test_malformed_json_line_skipped(self, tmp_path: Path) -> None:
        """Malformed JSON lines in tool-permission-events.jsonl are skipped (counted from phase 2)."""
        import yaml as yaml_mod

        capsule_dir = tmp_path / "cap_malformed"
        capsule_dir.mkdir()
        manifest = {
            "schema_version": "0.1.0",
            "run_id": "CAP-MAL",
            "created_at": "2024-01-01T00:00:00Z",
        }
        (capsule_dir / "capsule.yaml").write_text(yaml_mod.dump(manifest))
        (capsule_dir / "tool-permission-events.jsonl").write_text(
            "not valid json\n"
        )
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-MAL", capsule_dir, phase=1)
        assert report.incident_id == "INC-MAL"
        assert report.actions_taken is None

    def test_operator_actions_taken_used_when_no_denied(self, tmp_path: Path) -> None:
        """operator_inputs.actions_taken should be used when no denied events exist."""
        import yaml as yaml_mod

        capsule_dir = tmp_path / "cap_opactions"
        capsule_dir.mkdir()
        manifest = {
            "schema_version": "0.1.0",
            "run_id": "CAP-OPACT",
            "created_at": "2024-01-01T00:00:00Z",
        }
        (capsule_dir / "capsule.yaml").write_text(yaml_mod.dump(manifest))
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report(
            "INC-OPACT",
            capsule_dir,
            phase=2,
            operator_inputs={"actions_taken": ["Contacted CSIRT", "Isolated system"]},
        )
        assert report.actions_taken == ["Contacted CSIRT", "Isolated system"]

    def test_no_capsule_yaml_returns_report(self, tmp_path: Path) -> None:
        """NIS2Exporter should handle missing capsule.yaml gracefully."""
        capsule_dir = tmp_path / "cap_nocapsule"
        capsule_dir.mkdir()
        exporter = NIS2Exporter(cap006_available=False)
        report = exporter.build_nis2_report("INC-NOCAP", capsule_dir, phase=1)
        assert report.incident_id == "INC-NOCAP"


class TestNIS2UnreadableEventLines:
    """An event line that cannot be read must not leave actions_taken looking complete."""

    _DENIED = (
        '{"decision": "denied", "tool_name": "rm", "policy_id": "p/safety.rego",'
        ' "capsule_timestamp_utc": "2024-01-01T00:00:01Z"}'
    )

    @staticmethod
    def _capsule(tmp_path: Path, events: str) -> Path:
        import yaml as yaml_mod

        capsule_dir = tmp_path / "cap_unreadable"
        capsule_dir.mkdir()
        (capsule_dir / "capsule.yaml").write_text(
            yaml_mod.dump({"run_id": "CAP-U", "created_at": "2024-01-01T00:00:00Z"})
        )
        (capsule_dir / "tool-permission-events.jsonl").write_text(events)
        return capsule_dir

    @staticmethod
    def _actions_entry(report: NIS2IncidentReport):  # type: ignore[no-untyped-def]
        (entry,) = [e for e in report.completeness_summary if e.field_name == "actions_taken"]
        return entry

    def test_a_corrupt_line_beside_a_denial_makes_actions_partial_and_unverifiable(
        self, tmp_path: Path
    ) -> None:
        cap = self._capsule(tmp_path, self._DENIED + "\n{truncated\n")
        report = NIS2Exporter().build_nis2_report("INC-U1", cap, phase=2)

        assert report.actions_taken is not None and len(report.actions_taken) == 1
        entry = self._actions_entry(report)
        assert entry.status == COMPLETENESS_PARTIAL
        assert entry.evidence_source is EvidenceSource.unverifiable
        assert entry.evidence_ref is None
        assert "1 line(s)" in entry.reason
        validate_marked(report.completeness_summary)

    @pytest.mark.parametrize("line", ["[1, 2]", '"denied"', "42", "null"])
    def test_a_non_object_json_line_is_counted_not_a_crash(
        self, tmp_path: Path, line: str
    ) -> None:
        cap = self._capsule(tmp_path, f"{self._DENIED}\n{line}\n")
        report = NIS2Exporter().build_nis2_report("INC-U2", cap, phase=3)

        assert report.actions_taken is not None and len(report.actions_taken) == 1
        entry = self._actions_entry(report)
        assert entry.status == COMPLETENESS_PARTIAL
        assert entry.evidence_source is EvidenceSource.unverifiable

    def test_only_unreadable_lines_still_reports_the_gap(self, tmp_path: Path) -> None:
        cap = self._capsule(tmp_path, "nope\nalso nope\n")
        report = NIS2Exporter().build_nis2_report("INC-U3", cap, phase=2)

        assert report.actions_taken is None
        entry = self._actions_entry(report)
        assert entry.status == COMPLETENESS_PARTIAL
        assert entry.evidence_source is EvidenceSource.unverifiable
        assert "2 line(s)" in entry.reason

    def test_clean_lines_and_blank_lines_stay_capsule_verified(self, tmp_path: Path) -> None:
        # Edge: blank lines are not unreadable lines.
        cap = self._capsule(tmp_path, f"\n{self._DENIED}\n   \n")
        report = NIS2Exporter().build_nis2_report("INC-U4", cap, phase=2)

        entry = self._actions_entry(report)
        assert entry.status == COMPLETENESS_COMPLETE
        assert entry.evidence_source is EvidenceSource.capsule_verified
        assert entry.evidence_ref is not None


class TestNIS2BrokenSeal:
    """A52: capsule_verified only when the seal guard passes."""

    _DENIED = TestNIS2UnreadableEventLines._DENIED

    def _capsule(self, tmp_path: Path) -> Path:
        return TestNIS2UnreadableEventLines._capsule(tmp_path, self._DENIED + "\n")

    def test_a_broken_seal_turns_capsule_verified_into_unverifiable(
        self, tmp_path: Path
    ) -> None:
        cap = self._capsule(tmp_path)
        (cap / ".seal").write_text("not a seal directory")  # present, fails verification

        report = NIS2Exporter().build_nis2_report("INC-S1", cap, phase=2)

        by_field = {e.field_name: e for e in report.completeness_summary}
        entry = by_field["actions_taken"]
        assert entry.evidence_source is EvidenceSource.unverifiable
        assert entry.evidence_ref is None
        assert "seal_not_a_directory" in entry.reason
        assert entry.status == COMPLETENESS_COMPLETE  # the value is still there
        assert not any(
            e.evidence_source is EvidenceSource.capsule_verified
            for e in report.completeness_summary
        )
        validate_marked(report.completeness_summary)

    def test_operator_and_missing_entries_keep_their_labels_under_a_broken_seal(
        self, tmp_path: Path
    ) -> None:
        cap = self._capsule(tmp_path)
        (cap / ".seal").write_text("x")
        report = NIS2Exporter().build_nis2_report(
            "INC-S2", cap, phase=1,
            operator_inputs={"preliminary_classification": "unauthorized_tool_use"},
        )
        by_field = {e.field_name: e for e in report.completeness_summary}
        entry = by_field["preliminary_classification"]
        assert entry.evidence_source is EvidenceSource.operator_asserted
        assert "seal" not in entry.reason

    @pytest.mark.parametrize(
        ("how", "status"),
        [("edit-stream", "digest_mismatch"), ("corrupt-dsse", "invalid")],
    )
    def test_a_value_read_over_a_broken_seal_is_not_worded_as_established(
        self, how: str, status: str, tmp_path: Path
    ) -> None:
        cap = _sealed_capsule(tmp_path, "c")
        _damage(cap, how, tmp_path)

        report = NIS2Exporter().build_nis2_report(
            "INC-S4", cap, phase=2,
            operator_inputs={"preliminary_classification": "unauthorized_tool_use"},
        )

        assert report.seal_status == status
        reasons = {e.field_name: e.reason for e in report.completeness_summary}
        # Operator-supplied values were not read from the capsule.
        assert reasons["preliminary_classification"] == "Phase 1 required field — present"
        assert reasons["incident_id"] == "Phase 1 required field — present"

    def test_a_capsule_event_value_over_a_broken_seal_says_not_verified(
        self, tmp_path: Path
    ) -> None:
        cap = self._capsule(tmp_path)
        (cap / ".seal").write_text("not a seal directory")

        report = NIS2Exporter().build_nis2_report("INC-S5", cap, phase=2)

        reasons = {e.field_name: e.reason for e in report.completeness_summary}
        assert reasons["actions_taken"].startswith("Phase 2 field present but not verified; ")

    def test_a_value_under_a_seal_that_verifies_keeps_the_plain_wording(
        self, tmp_path: Path
    ) -> None:
        # A file added after sealing (``not_covered``) is not read; what is read is sealed.
        cap = _sealed_capsule(tmp_path, "late", late_streams=("trace.jsonl",))

        report = NIS2Exporter().build_nis2_report("INC-S6", cap, phase=1)

        assert report.seal_status == "not_covered"
        reasons = {e.field_name: e.reason for e in report.completeness_summary}
        assert reasons["incident_id"] == "Phase 1 required field — present"

    def test_a_never_sealed_capsule_keeps_capsule_verified(self, tmp_path: Path) -> None:
        cap = self._capsule(tmp_path)
        report = NIS2Exporter().build_nis2_report("INC-S3", cap, phase=2)
        by_field = {e.field_name: e for e in report.completeness_summary}
        assert by_field["actions_taken"].evidence_source is EvidenceSource.capsule_verified
        assert by_field["actions_taken"].evidence_ref is not None

    def test_the_seal_reason_is_named(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.compliance.export import _seal_guard
        from novafabric.trust.novaseal.capsule_verify import SealVerdict

        cap = self._capsule(tmp_path)
        (cap / ".seal").mkdir()

        def _broken(capsule_dir: Path, must_cover: object = ()) -> SealVerdict:
            return SealVerdict("invalid", "evidence_edited")

        monkeypatch.setattr(_seal_guard, "_verdict", _broken)
        report = NIS2Exporter().build_nis2_report("INC-S4", cap, phase=2)
        by_field = {e.field_name: e for e in report.completeness_summary}
        assert "reason: evidence_edited" in by_field["actions_taken"].reason
        assert (report.seal_status, report.seal_reason) == ("invalid", "evidence_edited")


class TestNIS2LegacyEventFile:
    """Older capsules spell the stream tool_permission_events.jsonl; its denials count."""

    _DENIED = TestNIS2UnreadableEventLines._DENIED
    _DENIED_LEGACY = _DENIED.replace('"rm"', '"curl"')

    @staticmethod
    def _capsule(tmp_path: Path, *, hyphen: str | None, legacy: str | None) -> Path:
        import yaml as yaml_mod

        cap = tmp_path / "cap_legacy"
        cap.mkdir()
        (cap / "capsule.yaml").write_text(
            yaml_mod.dump({"run_id": "CAP-L", "created_at": "2024-01-01T00:00:00Z"})
        )
        if hyphen is not None:
            (cap / "tool-permission-events.jsonl").write_text(hyphen)
        if legacy is not None:
            (cap / "tool_permission_events.jsonl").write_text(legacy)
        return cap

    def test_a_denial_in_the_legacy_file_is_listed_and_unverifiable(
        self, tmp_path: Path
    ) -> None:
        cap = self._capsule(tmp_path, hyphen=None, legacy=self._DENIED_LEGACY + "\n")
        report = NIS2Exporter().build_nis2_report("INC-L1", cap, phase=2)

        assert report.actions_taken is not None
        assert any("curl" in a for a in report.actions_taken)
        (entry,) = [e for e in report.completeness_summary if e.field_name == "actions_taken"]
        assert entry.status == COMPLETENESS_COMPLETE
        assert entry.evidence_source is EvidenceSource.unverifiable
        assert entry.evidence_ref is None
        assert "tool_permission_events.jsonl" in entry.reason

    def test_both_files_are_read(self, tmp_path: Path) -> None:
        cap = self._capsule(
            tmp_path, hyphen=self._DENIED + "\n", legacy=self._DENIED_LEGACY + "\n"
        )
        report = NIS2Exporter().build_nis2_report("INC-L2", cap, phase=2)
        assert report.actions_taken is not None
        assert len(report.actions_taken) == 2

    def test_an_unreadable_legacy_line_is_counted(self, tmp_path: Path) -> None:
        cap = self._capsule(tmp_path, hyphen=self._DENIED + "\n", legacy="{broken\n")
        report = NIS2Exporter().build_nis2_report("INC-L3", cap, phase=2)
        (entry,) = [e for e in report.completeness_summary if e.field_name == "actions_taken"]
        assert entry.status == COMPLETENESS_PARTIAL
        assert "1 line(s)" in entry.reason

    def test_hyphen_only_keeps_capsule_verified(self, tmp_path: Path) -> None:
        cap = self._capsule(tmp_path, hyphen=self._DENIED + "\n", legacy=None)
        report = NIS2Exporter().build_nis2_report("INC-L4", cap, phase=2)
        (entry,) = [e for e in report.completeness_summary if e.field_name == "actions_taken"]
        assert entry.evidence_source is EvidenceSource.capsule_verified


class TestNIS2DetectedAtOption:
    """``nova export-nis2 --detected-at``."""

    @staticmethod
    def _run(capsule: Path, out: Path, *extra: str):  # type: ignore[no-untyped-def]
        argv = ["export-nis2", str(capsule), "-o", str(out), "--incident-id", "i", *extra]
        return CliRunner().invoke(app, argv)

    def test_without_it_the_timestamp_is_missing(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        out = tmp_path / "nis2.json"
        assert self._run(minimal_capsule_dir, out).exit_code == 0
        report = NIS2IncidentReport.model_validate_json(out.read_text())
        assert report.first_detection_timestamp is None

    def test_with_it_the_operators_time_is_written(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        out = tmp_path / "nis2.json"
        result = self._run(minimal_capsule_dir, out, "--detected-at", "2024-01-02T09:30:00Z")
        assert result.exit_code == 0, result.output
        report = NIS2IncidentReport.model_validate_json(out.read_text())
        assert report.first_detection_timestamp == "2024-01-02T09:30:00+00:00"

    @pytest.mark.parametrize("value", ["2024-01-02T09:30:00", "soon", ""])
    def test_a_bad_value_writes_nothing(
        self, value: str, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        out = tmp_path / "nis2.json"
        result = self._run(minimal_capsule_dir, out, "--detected-at", value)
        assert result.exit_code == 2, result.output
        assert not out.exists()
