"""Ray attempt grouping over the golden capsules: committed, sealed, written by an earlier release.

The golden-capsule CI job runs this from the built wheel too. Ray itself is not needed.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from _golden_capsule import MANIFEST, RUNS, file_digests, fixture_dirs, materialise

from novafabric.adapters.ray_core import capture_task, new_invocation
from novafabric.evidence.ray_attempts import aggregate_ray_attempts

FIXTURES = fixture_dirs()


@pytest.fixture(params=FIXTURES, ids=[f.name for f in FIXTURES])
def golden(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    return materialise(request.param, tmp_path / "golden")


def test_there_is_a_golden_capsule() -> None:
    assert FIXTURES


def _call_under(parent: Path, store: Path) -> tuple[str, Path]:
    """A captured Ray call that names the capsule *parent*: its logical id and its capsule."""

    @capture_task("task", data_dir=store)
    def task() -> None: ...

    runs = json.loads((parent.parent / MANIFEST).read_text())["runs"]
    context = new_invocation(parent_run_id=runs[parent.name])
    task(nova_context=context)
    (manifest,) = store.glob("*/capsule.yaml")
    return context.logical_id, manifest.parent


def test_a_golden_capsule_is_a_parent_but_no_attempt_and_is_not_changed(
    golden: Path, tmp_path: Path
) -> None:
    alone = aggregate_ray_attempts([golden / run for run in RUNS])
    assert {r.name: r.reason for r in alone.rejected} == dict.fromkeys(RUNS, "not_a_ray_attempt")
    assert (alone.operations, alone.completeness) == ([], "partial")

    parent = golden / RUNS[0]
    logical_id, call = _call_under(parent, tmp_path / "store")
    report = aggregate_ray_attempts([call, parent, parent], expected_logical_ids=[logical_id])
    assert report.completeness == "complete"
    assert [o.logical_id for o in report.operations] == [logical_id]
    assert report.duplicate_deliveries == 1
    assert file_digests(golden) == json.loads((golden / MANIFEST).read_text())["files"]


@pytest.mark.parametrize("name", ["capsule.yaml", "model-calls.jsonl"])
def test_an_edited_golden_capsule_is_no_parent(golden: Path, tmp_path: Path, name: str) -> None:
    parent = golden / RUNS[0]
    logical_id, call = _call_under(parent, tmp_path / "store")
    path = parent / name
    data = path.read_bytes()
    assert b"1" in data
    path.write_bytes(data.replace(b"1", b"2", 1))

    report = aggregate_ray_attempts([call, parent], expected_logical_ids=[logical_id])
    assert [(r.name, r.reason) for r in report.rejected] == [(parent.name, "invalid_seal")]
    assert len(report.missing_parent_run_ids) == 1
    assert report.completeness == "partial"
