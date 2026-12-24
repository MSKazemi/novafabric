"""Derived aggregation of Ray attempt capsules. Ray itself is not needed."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from novafabric.adapters import ray_core
from novafabric.adapters._capsule import begin_capture
from novafabric.adapters.ray_core import capture_task, child_invocation, new_invocation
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


def _parent_and_child(store: Path) -> tuple[list[str], Path, Path]:
    """One call inside another: the logical ids, the parent capsule and the child capsule."""
    sent = [new_invocation()]

    @capture_task("child", data_dir=store)
    def child() -> None: ...

    @capture_task("parent", data_dir=store)
    def parent() -> str | None:
        sent.append(child_invocation())
        child(nova_context=sent[1])
        return sent[1].parent_run_id

    parent_run_id = parent(nova_context=sent[0])
    assert parent_run_id is not None
    (child_dir,) = [p.parent for p in store.glob("*/capsule.yaml") if p.parent.name != parent_run_id]
    return [c.logical_id for c in sent], store / parent_run_id, child_dir


def test_a_linked_parent_that_is_absent_is_named_until_it_arrives(tmp_path: Path) -> None:
    ids, parent, child = _parent_and_child(tmp_path)

    # Even when the caller expects only the child, or nothing at all.
    for expected in ([ids[1]], None):
        early = aggregate_ray_attempts([child], expected_logical_ids=expected)
        assert early.completeness == "partial"
        assert early.missing_parent_run_ids == [parent.name]
        assert early.missing_logical_ids == []

    late = aggregate_ray_attempts([child, parent], expected_logical_ids=ids)
    assert late.completeness == "complete"
    assert late.missing_parent_run_ids == []
    assert late == aggregate_ray_attempts([parent, child], expected_logical_ids=ids)
    # A leaf that is absent leaves no link behind: only the expected set can name it.
    assert aggregate_ray_attempts([parent]).completeness == "unknown"
    assert aggregate_ray_attempts([parent], expected_logical_ids=ids).missing_logical_ids == [ids[1]]


def test_an_unfinished_attempt_is_named_beside_the_one_that_succeeded(tmp_path: Path) -> None:
    logical_id, capsules = _two_attempts(tmp_path)
    (lost,) = [c for c in capsules if "status: failure" in (c / "capsule.yaml").read_text()]
    (lost / "capsule.yaml").unlink()  # what a worker that died in the call leaves

    for expected in ([logical_id], None):
        report = aggregate_ray_attempts(capsules, expected_logical_ids=expected)
        assert [(r.name, r.reason) for r in report.rejected] == [(lost.name, "incomplete_capture")]
        assert [[a.status for a in o.attempts] for o in report.operations] == [["success"]]
        assert report.completeness == "partial"


def test_an_unusable_parent_is_missing_too(tmp_path: Path) -> None:
    ids, parent, child = _parent_and_child(tmp_path / "store")
    other = Path(shutil.copytree(parent, tmp_path / "other"))
    with (other / "trace.jsonl").open("a", encoding="utf-8") as stream:
        stream.write("{}\n")
    conflict = aggregate_ray_attempts([parent, other, child], expected_logical_ids=ids)
    assert [c.run_id for c in conflict.conflicts] == [parent.name]
    assert conflict.missing_parent_run_ids == [parent.name]

    (parent / "capsule.yaml").unlink()
    died = aggregate_ray_attempts([parent, child], expected_logical_ids=ids)
    assert [(r.name, r.reason) for r in died.rejected] == [(parent.name, "incomplete_capture")]
    assert died.missing_parent_run_ids == [parent.name]
    assert died.completeness == "partial"


def test_a_parent_of_another_kind_counts_only_when_something_links_to_it(tmp_path: Path) -> None:
    driver = begin_capture(framework="driver", run_name="driver", data_dir=tmp_path)
    driver.finish()

    @capture_task("task", data_dir=tmp_path)
    def task() -> None: ...

    context = new_invocation(parent_run_id=driver.run_id)
    task(nova_context=context)
    (called,) = [p.parent for p in tmp_path.glob("*/capsule.yaml") if p.parent.name != driver.run_id]

    linked = aggregate_ray_attempts(
        [driver.cap_dir, called], expected_logical_ids=[context.logical_id]
    )
    assert linked.completeness == "complete"
    assert [o.logical_id for o in linked.operations] == [context.logical_id]

    alone = aggregate_ray_attempts([driver.cap_dir])
    assert [r.reason for r in alone.rejected] == ["not_a_ray_attempt"]


def test_a_parent_link_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    ids, _, child = _parent_and_child(tmp_path)
    manifest = yaml.safe_load((child / "capsule.yaml").read_text())
    manifest["extensions"][ray_attempts.EXTENSION_KEY]["parent_run_id"] = ["x"]
    (child / "capsule.yaml").write_text(yaml.safe_dump(manifest))

    report = aggregate_ray_attempts([child], expected_logical_ids=[ids[1]])
    assert [r.name for r in report.rejected] == [child.name]
    assert report.completeness == "partial"


def test_extension_key_matches_the_adapter_and_ray_is_not_imported() -> None:
    assert ray_attempts.EXTENSION_KEY == ray_core.EXTENSION_KEY
    source = Path(ray_attempts.__file__).read_text(encoding="utf-8")
    assert "import ray\n" not in source and 'import_module("ray")' not in source
