"""Derived aggregation of Ray attempt capsules. Ray itself is not needed."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from novafabric.adapters import ray_core
from novafabric.adapters.ray_core import capture_task, new_invocation
from novafabric.evidence import ray_attempts
from novafabric.evidence.ray_attempts import aggregate_ray_attempts


def _two_attempts(store: Path) -> tuple[str, list[Path]]:
    """Two captured executions of one logical operation: the first fails."""
    calls: list[int] = []

    @capture_task("flaky", data_dir=store)
    def flaky() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")

    context = new_invocation()
    with pytest.raises(RuntimeError):
        flaky(nova_context=context)
    flaky(nova_context=context)
    return context.logical_id, sorted(p.parent for p in store.glob("*/capsule.yaml"))


def test_attempts_are_grouped_and_duplicate_delivery_changes_nothing(tmp_path: Path) -> None:
    logical_id, capsules = _two_attempts(tmp_path / "store")
    before = {p: p.read_bytes() for c in capsules for p in c.rglob("*") if p.is_file()}
    copy = Path(shutil.copytree(capsules[0], tmp_path / "again"))

    once = aggregate_ray_attempts(capsules, expected_logical_ids=[logical_id])
    twice = aggregate_ray_attempts(
        [copy, *reversed(capsules), capsules[1]], expected_logical_ids=[logical_id]
    )

    assert once.completeness == "complete"
    assert [o.logical_id for o in once.operations] == [logical_id]
    assert sorted(a.status for a in once.operations[0].attempts) == ["failure", "success"]
    assert twice.duplicate_deliveries == 2
    assert twice.model_copy(update={"duplicate_deliveries": 0}) == once
    assert {p: p.read_bytes() for c in capsules for p in c.rglob("*") if p.is_file()} == before


def test_expected_set_decides_complete_partial_or_unknown(tmp_path: Path) -> None:
    logical_id, capsules = _two_attempts(tmp_path)
    missing = new_invocation().logical_id

    partial = aggregate_ray_attempts(capsules, expected_logical_ids=[logical_id, missing])
    assert partial.completeness == "partial"
    assert partial.missing_logical_ids == [missing]

    extra = aggregate_ray_attempts(capsules, expected_logical_ids=[missing])
    assert extra.unexpected_logical_ids == [logical_id]

    assert aggregate_ray_attempts(capsules).completeness == "unknown"
    with pytest.raises(ValueError):
        aggregate_ray_attempts(capsules, expected_logical_ids=[])
    with pytest.raises(TypeError):
        aggregate_ray_attempts(capsules, expected_logical_ids=logical_id)


def test_same_capsule_id_with_another_digest_is_invalid(tmp_path: Path) -> None:
    logical_id, capsules = _two_attempts(tmp_path / "store")
    other = Path(shutil.copytree(capsules[0], tmp_path / "other"))
    with (other / "trace.jsonl").open("a", encoding="utf-8") as stream:
        stream.write("{}\n")

    report = aggregate_ray_attempts([*capsules, other], expected_logical_ids=[logical_id])

    assert [c.run_id for c in report.conflicts] == [capsules[0].name]
    assert len(report.conflicts[0].digests) == 2
    assert [a.run_id for a in report.operations[0].attempts] == [capsules[1].name]
    assert report.completeness == "partial"


def test_unusable_input_is_reported_and_is_never_complete(tmp_path: Path) -> None:
    logical_id, capsules = _two_attempts(tmp_path / "store")
    died = tmp_path / "died"
    died.mkdir()
    (died / "trace.jsonl").write_text("{}\n", encoding="utf-8")
    linked = Path(shutil.copytree(capsules[0], tmp_path / "linked"))
    (linked / "leak").symlink_to(died / "trace.jsonl")
    absent = tmp_path / "absent"

    report = aggregate_ray_attempts(
        [*capsules, died, linked, absent], expected_logical_ids=[logical_id]
    )

    assert {r.name: r.reason for r in report.rejected} == {
        "absent": "unreadable",
        "died": "incomplete_capture",
        "linked": "unreadable",
    }
    assert report.completeness == "partial"


def test_extension_key_matches_the_adapter_and_ray_is_not_imported() -> None:
    assert ray_attempts.EXTENSION_KEY == ray_core.EXTENSION_KEY
    source = Path(ray_attempts.__file__).read_text(encoding="utf-8")
    assert "import ray\n" not in source and 'import_module("ray")' not in source
