"""Completeness of a capsule whose manifest is damaged or oddly shaped."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric.evidence.completeness import compute_completeness, compute_coverage


def _capsule(tmp_path: Path, manifest: str | None) -> Path:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    if manifest is not None:
        (capsule / "capsule.yaml").write_text(manifest)
    (capsule / "model-calls.jsonl").write_text('{"model": "m"}\n')
    return capsule


@pytest.mark.parametrize("block", ["capture:\n", "capture: text\n", "capture: [a]\n"])
def test_a_capture_block_that_is_no_mapping_states_nothing(tmp_path: Path, block: str) -> None:
    capsule = _capsule(tmp_path, "run_id: r\n" + block)

    assertion = compute_completeness(capsule, "r")

    assert assertion.dropped_counts == {}
    assert assertion.event_counts["model-calls.jsonl"] == 1
    assert compute_coverage(capsule, "r").not_captured == []


@pytest.mark.parametrize("count", ["many", "", ".inf", "-1", "true", "[1]"])
def test_an_unusable_drop_count_is_refused_and_never_read_as_none(
    tmp_path: Path, count: str
) -> None:
    capsule = _capsule(
        tmp_path, f"run_id: r\ncapture:\n  dropped_counts:\n    trace.jsonl: {count}\n"
    )

    for compute in (compute_completeness, compute_coverage):
        with pytest.raises(CapsuleRequiredFileError, match="dropped_counts"):
            compute(capsule, "r")


@pytest.mark.parametrize("counts", ["3", "many", "[1]"])
def test_drop_counts_that_are_no_mapping_are_refused(tmp_path: Path, counts: str) -> None:
    capsule = _capsule(tmp_path, f"run_id: r\ncapture:\n  dropped_counts: {counts}\n")

    with pytest.raises(CapsuleRequiredFileError, match="dropped_counts"):
        compute_completeness(capsule, "r")


@pytest.mark.parametrize("manifest", [None, "", "a: [\n", "- a\n", "text\n"])
def test_coverage_says_when_the_manifest_could_not_be_read(
    tmp_path: Path, manifest: str | None
) -> None:
    report = compute_coverage(_capsule(tmp_path, manifest), "r")

    assert any("capsule.yaml is absent or is not a mapping" in line for line in report.not_captured)
