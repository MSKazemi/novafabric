# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Tests for AnnexIVExporter (cap-002)."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import jsonschema
import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import EventRecorder
from novafabric.capture.finalize import evidence_digests
from novafabric.cli.main import app
from novafabric.compliance.export.annex_iv import (
    AnnexIVExporter,
    _assess_completeness,
    _resolve,
)
from novafabric.compliance.export.models import (
    COMPLETENESS_COMPLETE,
    COMPLETENESS_MISSING,
    COMPLETENESS_PARTIAL,
    AnnexIVElement,
)
from novafabric.compliance.export.provenance import EvidenceSource, validate_marked
from novafabric.compliance.tool_permission.models import ToolPermissionEvent

from .test_seal_invalid_is_refused import _sealed_capsule


class TestAnnexIVEvidenceSource:
    """ADR-0197: every Annex IV element must be honestly provenance-marked."""

    def test_every_element_marked(self, minimal_capsule_dir: Path) -> None:
        doc = AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)
        for elem in doc.elements:
            assert elem.evidence_source is not None, elem.element_id

    def test_completeness_summary_marked_and_valid(
        self, minimal_capsule_dir: Path
    ) -> None:
        doc = AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)
        summary = doc.completeness_summary()
        for entry in summary:
            assert entry.evidence_source is not None
        validate_marked(summary)  # must not raise

    def test_operator_declared_is_asserted(self, minimal_capsule_dir: Path) -> None:
        doc = AnnexIVExporter().build_annex_iv_document(
            "DEP-1", minimal_capsule_dir, operator_overrides={1: "operator text"}
        )
        overridden = next(e for e in doc.elements if e.element_id == 1)
        assert overridden.evidence_source is EvidenceSource.operator_asserted

    def test_capsule_verified_carries_ref(self, minimal_capsule_dir: Path) -> None:
        doc = AnnexIVExporter().build_annex_iv_document("DEP-1", minimal_capsule_dir)
        for elem in doc.elements:
            if elem.evidence_source is EvidenceSource.capsule_verified:
                assert elem.evidence_ref is not None
                assert elem.evidence_ref.content_digest.startswith("sha256:")
                break

_SCHEMA_PATH = (
    Path(__file__).parents[3]
    / "src" / "novafabric" / "schemas" / "annex-iv-document.schema.json"
)


class TestResolve:
    def test_simple_key(self) -> None:
        assert _resolve({"a": 1}, "a") == 1

    def test_nested_key(self) -> None:
        assert _resolve({"a": {"b": 2}}, "a.b") == 2

    def test_missing_key(self) -> None:
        assert _resolve({"a": 1}, "b") is None

    def test_non_dict_mid_path(self) -> None:
        assert _resolve({"a": "string_not_dict"}, "a.b") is None

    def test_none_obj_mid_path(self) -> None:
        assert _resolve({"a": None}, "a.b") is None


class TestAssessCompleteness:
    def test_operator_declared_always_missing(self) -> None:
        result = _assess_completeness({}, [], [], "operator_declared")
        assert result == COMPLETENESS_MISSING

    def test_no_required_no_optional_is_missing(self) -> None:
        result = _assess_completeness({}, [], [], "capsule_derived")
        assert result == COMPLETENESS_MISSING

    def test_no_required_optional_present_complete(self) -> None:
        result = _assess_completeness({"a": 1}, [], ["a"], "capsule_derived")
        assert result == COMPLETENESS_COMPLETE

    def test_no_required_optional_all_missing_is_missing(self) -> None:
        result = _assess_completeness({}, [], ["a"], "capsule_derived")
        assert result == COMPLETENESS_MISSING

    @pytest.mark.parametrize("required", [["a"], []])
    def test_partly_covering_fields_are_never_complete(self, required: list[str]) -> None:
        result = _assess_completeness(
            {"a": 1}, required, ["a"], "capsule_derived", capsule_can_complete=False
        )
        assert result == COMPLETENESS_PARTIAL

    def test_a_count_of_zero_is_not_evidence(self) -> None:
        manifest = {"model_call_count": 0}
        result = _assess_completeness(manifest, ["model_call_count"], [], "capsule_derived")
        assert result == COMPLETENESS_MISSING

    def test_all_required_present_complete(self) -> None:
        result = _assess_completeness({"a": 1, "b": 2}, ["a", "b"], [], "capsule_derived")
        assert result == COMPLETENESS_COMPLETE

    def test_required_missing_optional_present_partial(self) -> None:
        result = _assess_completeness({"b": 2}, ["a"], ["b"], "capsule_derived")
        assert result == COMPLETENESS_PARTIAL

    def test_required_missing_no_optional_missing(self) -> None:
        result = _assess_completeness({}, ["a"], [], "capsule_derived")
        assert result == COMPLETENESS_MISSING


class TestAnnexIVExporter:
    def test_15_elements_returned(self, minimal_capsule_dir: Path) -> None:
        exporter = AnnexIVExporter()
        doc = exporter.build_annex_iv_document("deploy-001", minimal_capsule_dir)
        assert len(doc.elements) == 15

    def test_element_ids_1_through_15(self, minimal_capsule_dir: Path) -> None:
        exporter = AnnexIVExporter()
        doc = exporter.build_annex_iv_document("deploy-001", minimal_capsule_dir)
        ids = [e.element_id for e in doc.elements]
        assert ids == list(range(1, 16))

    def test_what_a_capsule_alone_supports(self, minimal_capsule_dir: Path) -> None:
        """Only the run record is complete from a capsule; the rest is partial or missing."""
        doc = AnnexIVExporter().build_annex_iv_document("deploy-test", minimal_capsule_dir)

        flags = {e.element_id: e.completeness_flag for e in doc.elements}
        by_flag = {
            flag: sorted(i for i, f in flags.items() if f == flag) for flag in set(flags.values())
        }
        assert by_flag == {
            COMPLETENESS_COMPLETE: [13],
            COMPLETENESS_PARTIAL: [1, 2, 3, 12, 14],
            COMPLETENESS_MISSING: [4, 5, 6, 7, 8, 9, 10, 11, 15],
        }
        operator = [e for e in doc.elements if e.population_method == "operator_declared"]
        assert [e.element_id for e in operator] == [5, 6, 7, 8, 10]
        assert all(e.content and e.content.startswith("[OPERATOR REQUIRED]") for e in operator)

    def test_a_secret_scan_is_no_test_report(self, minimal_capsule_dir: Path) -> None:
        (minimal_capsule_dir / "redaction-proof.json").write_text("{}")
        doc = AnnexIVExporter().build_annex_iv_document("deploy-test", minimal_capsule_dir)

        element = doc.elements[14]
        assert element.completeness_flag == COMPLETENESS_MISSING
        assert element.evidence_source is EvidenceSource.unverifiable
        assert "file:redaction-proof.json" not in element.evidence_refs

    @pytest.mark.parametrize(
        ("content", "flag"), [("{}", COMPLETENESS_PARTIAL), ("", COMPLETENESS_MISSING)]
    )
    def test_eval_results_are_part_of_a_test_report(
        self, content: str, flag: str, minimal_capsule_dir: Path
    ) -> None:
        manifest = minimal_capsule_dir / "capsule.yaml"
        manifest.write_text(manifest.read_text() + "eval_results_ref: evals.json\n")
        (minimal_capsule_dir / "evals.json").write_text(content)
        doc = AnnexIVExporter().build_annex_iv_document("deploy-test", minimal_capsule_dir)

        assert [doc.elements[i - 1].completeness_flag for i in (4, 9, 15)] == [flag] * 3

    def test_schema_validation(self, minimal_capsule_dir: Path) -> None:
        """JSON output must validate against the JSON Schema."""
        import json

        schema = json.loads(_SCHEMA_PATH.read_text())
        exporter = AnnexIVExporter()
        doc = exporter.build_annex_iv_document("deploy-schema-test", minimal_capsule_dir)
        # Use by_alias=True so @context/@type are included, then remove unknown keys
        doc_dict = doc.model_dump(mode="json", by_alias=True)
        # Remove the internal alias keys that don't appear in the schema properties
        # (context/document_type are internal Pydantic fields; @context/@type are JSON-LD)
        doc_dict.pop("context", None)
        doc_dict.pop("document_type", None)
        jsonschema.validate(instance=doc_dict, schema=schema)

    def test_operator_override_marks_complete(self, minimal_capsule_dir: Path) -> None:
        exporter = AnnexIVExporter()
        doc = exporter.build_annex_iv_document(
            "deploy-override",
            minimal_capsule_dir,
            operator_overrides={7: "ISO/IEC 42001:2023 applied"},
        )
        elem7 = next(e for e in doc.elements if e.element_id == 7)
        assert elem7.completeness_flag == COMPLETENESS_COMPLETE
        assert "ISO/IEC 42001:2023" in elem7.content

    def test_missing_capsule_yaml_raises(self, tmp_path: Path) -> None:
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        exporter = AnnexIVExporter()
        with pytest.raises(FileNotFoundError, match="capsule.yaml"):
            exporter.build_annex_iv_document("deploy-fail", empty_dir)

    def test_deployment_id_in_document(self, minimal_capsule_dir: Path) -> None:
        exporter = AnnexIVExporter()
        doc = exporter.build_annex_iv_document("my-agent-v2", minimal_capsule_dir)
        assert doc.deployment_id == "my-agent-v2"

    def test_generated_at_present(self, minimal_capsule_dir: Path) -> None:
        exporter = AnnexIVExporter()
        doc = exporter.build_annex_iv_document("deploy-ts", minimal_capsule_dir)
        assert doc.generated_at

    def test_element_evidence_refs_contain_run_id(self, minimal_capsule_dir: Path) -> None:
        exporter = AnnexIVExporter()
        doc = exporter.build_annex_iv_document("deploy-ev", minimal_capsule_dir)
        # At least one element should reference the capsule run_id
        all_refs = [ref for e in doc.elements for ref in e.evidence_refs]
        capsule_refs = [r for r in all_refs if r.startswith("capsule:")]
        assert len(capsule_refs) > 0

    def test_completeness_summary_length_15(self, minimal_capsule_dir: Path) -> None:
        exporter = AnnexIVExporter()
        doc = exporter.build_annex_iv_document("deploy-cs", minimal_capsule_dir)
        summary = doc.completeness_summary()
        assert len(summary) == 15

    def test_capsule_yaml_not_dict_raises(self, tmp_path: Path) -> None:
        bad_dir = tmp_path / "bad_capsule"
        bad_dir.mkdir()
        (bad_dir / "capsule.yaml").write_text("- just a list\n- not a dict\n")
        exporter = AnnexIVExporter()
        with pytest.raises(ValueError, match="did not parse as a dict"):
            exporter.build_annex_iv_document("deploy-bad", bad_dir)

    def test_custom_mapping_path(self, minimal_capsule_dir: Path, tmp_path: Path) -> None:
        default_mapping_path = (
            Path(__file__).parents[3]
            / "src" / "novafabric" / "compliance" / "export" / "annex_iv_mapping.yaml"
        )
        custom_mapping = tmp_path / "custom_mapping.yaml"
        custom_mapping.write_text(default_mapping_path.read_text())
        exporter = AnnexIVExporter(mapping_path=custom_mapping)
        doc = exporter.build_annex_iv_document("deploy-custom-map", minimal_capsule_dir)
        assert len(doc.elements) == 15

    def test_renderer_json_ld_output(self, minimal_capsule_dir: Path, tmp_path: Path) -> None:
        """JSON-LD file must be created without requiring WeasyPrint."""
        exporter = AnnexIVExporter()
        doc = exporter.build_annex_iv_document("deploy-render", minimal_capsule_dir)
        from novafabric.compliance.export.renderer import DocumentRenderer
        renderer = DocumentRenderer()
        json_ld_path, pdf_path = renderer.render(doc, tmp_path / "out", pdf=False)
        assert json_ld_path.exists()
        assert pdf_path is None
        # Verify JSON-LD content
        import json
        data = json.loads(json_ld_path.read_text())
        assert data.get("@type") == "AnnexIVDocument"
        assert "elements" in data


def _score(capsule: Path) -> None:
    """``nova eval offline --emit-score``, as a user runs it."""
    argv = ["eval", "offline", "--capsule", str(capsule), "--check", "coverage"]
    result = CliRunner().invoke(app, [*argv, "--declared-tools", "search", "--emit-score"])
    assert result.exit_code == 0, result.output


def _approval(capsule: Path) -> None:
    EventRecorder(capsule, run_id=capsule.name, capsule_id=capsule.name).record_human_approval(
        approver_id="user:alice", action="approved", target_run_id=capsule.name
    )


def _permission(capsule: Path) -> None:
    writer = CapsuleWriter(capsule.name, capsule.parent)
    writer.open()
    writer.append_tool_permission_event(
        ToolPermissionEvent(
            capsule_id=capsule.name,
            event_id="e1",
            tool_name="rm",
            tool_id="tool:rm",
            policy_id="p",
            permission_level="filesystem",
            decision="denied",
            authorising_identity="user:alice",
            human_approval_required=False,
            decision_latency_ms=1,
            capsule_timestamp_utc="2024-01-01T00:00:01Z",
        ).model_dump()
    )


def _legacy_permission(capsule: Path) -> None:
    _permission(capsule)
    (capsule / "tool-permission-events.jsonl").rename(capsule / "tool_permission_events.jsonl")


def _list_files(capsule: Path) -> None:
    """Record every file's digest in the manifest, as finalizing a capture does."""
    path = capsule / "capsule.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest["evidence_digests"] = evidence_digests(capsule)
    path.write_text(yaml.safe_dump(manifest))


_PRODUCERS = [
    (_score, "scores.jsonl", (4, 9, 15)),
    (_approval, "human_approvals.jsonl", (11,)),
    (_permission, "tool-permission-events.jsonl", (11,)),
    (_legacy_permission, "tool_permission_events.jsonl", (11,)),
]


def _elements(capsule: Path, ids: tuple[int, ...]) -> list[AnnexIVElement]:
    doc = AnnexIVExporter().build_annex_iv_document("dep", capsule)
    return [doc.elements[i - 1] for i in ids]


class TestRecordFilesAreEvidence:
    """Records a capsule holds count, as ``partial``, for the element they speak to."""

    @pytest.mark.parametrize(("produce", "name", "ids"), _PRODUCERS)
    def test_a_record_the_manifest_does_not_list_is_partial_and_unverifiable(
        self,
        produce: Callable[[Path], None],
        name: str,
        ids: tuple[int, ...],
        minimal_capsule_dir: Path,
    ) -> None:
        produce(minimal_capsule_dir)

        for element in _elements(minimal_capsule_dir, ids):
            assert element.completeness_flag == COMPLETENESS_PARTIAL, element.element_id
            assert element.evidence_source is EvidenceSource.unverifiable
            assert element.evidence_ref is None
            assert f"file:{name}" in element.evidence_refs
            assert f"{name} (1)" in (element.content or "")

    @pytest.mark.parametrize(("produce", "name", "ids"), _PRODUCERS)
    def test_a_record_the_manifest_lists_is_capsule_verified(
        self,
        produce: Callable[[Path], None],
        name: str,
        ids: tuple[int, ...],
        minimal_capsule_dir: Path,
    ) -> None:
        produce(minimal_capsule_dir)
        _list_files(minimal_capsule_dir)

        for element in _elements(minimal_capsule_dir, ids):
            assert element.completeness_flag == COMPLETENESS_PARTIAL, element.element_id
            assert element.evidence_source is EvidenceSource.capsule_verified

        with (minimal_capsule_dir / name).open("a") as stream:
            stream.write("\n")  # no longer the bytes the manifest lists
        for element in _elements(minimal_capsule_dir, ids):
            assert element.evidence_source is EvidenceSource.unverifiable

    @pytest.mark.parametrize("content", ["", "junk\n", "{}\n", "null\n[1]\n"])
    def test_a_file_with_no_record_is_no_evidence(
        self, content: str, minimal_capsule_dir: Path
    ) -> None:
        for _, name, _ in _PRODUCERS:
            (minimal_capsule_dir / name).write_text(content)

        for element in _elements(minimal_capsule_dir, (4, 9, 11, 15)):
            assert element.completeness_flag == COMPLETENESS_MISSING, element.element_id
            assert "No such record is in the capsule." in (element.content or "")

    def test_a_linked_file_is_not_read(self, minimal_capsule_dir: Path, tmp_path: Path) -> None:
        _score(minimal_capsule_dir)
        outside = tmp_path / "outside.jsonl"
        (minimal_capsule_dir / "scores.jsonl").rename(outside)
        (minimal_capsule_dir / "scores.jsonl").symlink_to(outside)

        for element in _elements(minimal_capsule_dir, (4, 9, 15)):
            assert element.completeness_flag == COMPLETENESS_MISSING
            assert "Not read, so not counted: scores.jsonl." in (element.content or "")
            assert "No such record is in the capsule." not in (element.content or "")

    def test_a_score_file_added_after_sealing_is_not_read(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        _score(minimal_capsule_dir)
        sealed = _sealed_capsule(tmp_path, "sealed")
        shutil.copy(minimal_capsule_dir / "scores.jsonl", sealed / "scores.jsonl")

        doc = AnnexIVExporter().build_annex_iv_document("dep", sealed)

        assert doc.seal_status == "not_covered"
        assert [doc.elements[i - 1].completeness_flag for i in (4, 9, 15)] == ["missing"] * 3
