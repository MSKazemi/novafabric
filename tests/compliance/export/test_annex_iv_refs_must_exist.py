"""Annex IV completeness reads the files a manifest refers to.

An empty manifest value counts as absent, and a ``*_ref`` key such as
``environment_ref`` counts only when the file it names is a regular file inside
the capsule. An element's ``file:`` evidence refs list only files that are there.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from novafabric.compliance.export.annex_iv import AnnexIVExporter, _assess_completeness
from novafabric.compliance.export.models import (
    COMPLETENESS_COMPLETE,
    COMPLETENESS_MISSING,
    COMPLETENESS_PARTIAL,
)


def _element(capsule_dir: Path, element_id: int):  # type: ignore[no-untyped-def]
    doc = AnnexIVExporter().build_annex_iv_document("dep-1", capsule_dir)
    return next(e for e in doc.elements if e.element_id == element_id)


def _rewrite_manifest(capsule_dir: Path, **changes: object) -> None:
    path = capsule_dir / "capsule.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest.update(changes)
    path.write_text(yaml.dump(manifest))


# -- end to end through the exporter ------------------------------------------


def test_environment_ref_without_env_lock_is_not_complete(minimal_capsule_dir: Path) -> None:
    assert not (minimal_capsule_dir / "env.lock").exists()
    elem = _element(minimal_capsule_dir, 12)
    # host is there and novafabric_version (optional) is there: partial, not complete.
    assert elem.completeness_flag == COMPLETENESS_PARTIAL
    assert "file:env.lock" not in elem.evidence_refs


def test_environment_ref_with_env_lock_is_complete(minimal_capsule_dir: Path) -> None:
    (minimal_capsule_dir / "env.lock").write_text("python: '3.12'\n")
    elem = _element(minimal_capsule_dir, 12)
    assert elem.completeness_flag == COMPLETENESS_COMPLETE
    assert "file:env.lock" in elem.evidence_refs


def test_an_empty_host_block_is_not_evidence(minimal_capsule_dir: Path) -> None:
    (minimal_capsule_dir / "env.lock").write_text("python: '3.12'\n")
    _rewrite_manifest(minimal_capsule_dir, host={})
    assert _element(minimal_capsule_dir, 12).completeness_flag != COMPLETENESS_COMPLETE


def test_model_calls_ref_with_its_file_stays_complete(minimal_capsule_dir: Path) -> None:
    # The fixture carries model-calls.jsonl, so element 2 is unchanged.
    assert _element(minimal_capsule_dir, 2).completeness_flag == COMPLETENESS_COMPLETE


def test_a_ref_that_is_a_symlink_is_not_evidence(
    minimal_capsule_dir: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside-env.lock"
    outside.write_text("python: '3.12'\n")
    (minimal_capsule_dir / "env.lock").symlink_to(outside)
    elem = _element(minimal_capsule_dir, 12)
    assert elem.completeness_flag != COMPLETENESS_COMPLETE
    assert "file:env.lock" not in elem.evidence_refs


def test_a_ref_that_leaves_the_capsule_is_not_evidence(
    minimal_capsule_dir: Path,
) -> None:
    (minimal_capsule_dir.parent / "env.lock").write_text("python: '3.12'\n")
    _rewrite_manifest(minimal_capsule_dir, environment_ref="../env.lock")
    elem = _element(minimal_capsule_dir, 12)
    assert elem.completeness_flag != COMPLETENESS_COMPLETE
    assert "file:../env.lock" not in elem.evidence_refs


# -- _assess_completeness directly --------------------------------------------


def test_empty_values_are_absent() -> None:
    for empty in ("", [], {}):
        assert (
            _assess_completeness({"a": empty}, ["a"], [], "capsule_derived")
            == COMPLETENESS_MISSING
        ), empty


def test_zero_and_false_are_values() -> None:
    for value in (0, False):
        assert (
            _assess_completeness({"a": value}, ["a"], [], "capsule_derived")
            == COMPLETENESS_COMPLETE
        ), value


def test_a_ref_needs_its_file_when_the_capsule_is_given(tmp_path: Path) -> None:
    manifest = {"trace_ref": "trace.jsonl"}
    assert (
        _assess_completeness(
            manifest, ["trace_ref"], [], "capsule_derived", capsule_dir=tmp_path
        )
        == COMPLETENESS_MISSING
    )
    (tmp_path / "trace.jsonl").write_text("")
    assert (
        _assess_completeness(
            manifest, ["trace_ref"], [], "capsule_derived", capsule_dir=tmp_path
        )
        == COMPLETENESS_COMPLETE
    )


def test_a_non_string_ref_is_absent_when_the_capsule_is_given(tmp_path: Path) -> None:
    assert (
        _assess_completeness(
            {"trace_ref": 7}, ["trace_ref"], [], "capsule_derived", capsule_dir=tmp_path
        )
        == COMPLETENESS_MISSING
    )


def test_a_nested_ref_key_is_checked_as_a_file(tmp_path: Path) -> None:
    manifest = {"evals": {"results_ref": "evals/results.json"}}
    assert (
        _assess_completeness(
            manifest, [], ["evals.results_ref"], "capsule_derived", capsule_dir=tmp_path
        )
        == COMPLETENESS_PARTIAL
    )
    (tmp_path / "evals").mkdir()
    (tmp_path / "evals" / "results.json").write_text("{}")
    assert (
        _assess_completeness(
            manifest, [], ["evals.results_ref"], "capsule_derived", capsule_dir=tmp_path
        )
        == COMPLETENESS_COMPLETE
    )
