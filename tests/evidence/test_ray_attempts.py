"""Derived aggregation of Ray attempt capsules. Ray itself is not needed."""
from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from _seal_capsule import seal_in_place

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


def test_a_manifest_over_the_size_limit_is_refused_and_never_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logical_id, capsules = _two_attempts(tmp_path)
    size = max((c / "capsule.yaml").stat().st_size for c in capsules)
    monkeypatch.setattr(ray_attempts, "_MAX_MANIFEST_BYTES", size + 1000)
    big = capsules[1] / "capsule.yaml"
    with big.open("a", encoding="utf-8") as stream:
        stream.write("# " + "x" * 2000 + "\n")

    report = aggregate_ray_attempts(capsules, expected_logical_ids=[logical_id])

    assert {r.name: r.reason for r in report.rejected} == {capsules[1].name: "unreadable"}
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


def _missing(capsule: Path) -> None:
    (capsule / "env.lock").unlink()


def _shorter(capsule: Path) -> None:
    path = capsule / "env.lock"
    path.write_bytes(path.read_bytes()[:100])


def _manifest_cut_in_a_line(capsule: Path) -> None:
    path = capsule / "capsule.yaml"
    path.write_bytes(path.read_bytes()[:-3])


def _manifest_cut_after_the_status(capsule: Path) -> None:
    path = capsule / "capsule.yaml"
    text = path.read_text()
    end = text.index("\n", text.index("\nstatus: ") + 1)
    path.write_text(text[: end + 1])


@pytest.mark.parametrize(
    "cut", [_missing, _shorter, _manifest_cut_in_a_line, _manifest_cut_after_the_status]
)
def test_a_collection_that_stopped_half_way_is_never_complete(
    tmp_path: Path, cut: Callable[[Path], None]
) -> None:
    logical_id, capsules = _two_attempts(tmp_path / "store")
    collected = [Path(shutil.copytree(c, tmp_path / "collected" / c.name)) for c in capsules]
    cut(collected[0])

    early = aggregate_ray_attempts(collected, expected_logical_ids=[logical_id])
    assert early.completeness == "partial"
    assert [(r.name, r.reason) for r in early.rejected] == [(capsules[0].name, "damaged_copy")]
    assert [[a.run_id for a in o.attempts] for o in early.operations] == [[capsules[1].name]]
    # Beside the whole copy, the same run id has two digests, and the damaged one is named.
    cut_copy = collected[0].rename(tmp_path / "cut")
    both = aggregate_ray_attempts([cut_copy, *capsules], expected_logical_ids=[logical_id])
    assert both.completeness == "partial"
    assert [c.run_id for c in both.conflicts] == [capsules[0].name]
    assert [r.name for r in both.rejected] == ["cut"]
    # Collected again in its place, it is as if nothing had happened.
    shutil.copytree(capsules[0], collected[0])
    late = aggregate_ray_attempts(collected, expected_logical_ids=[logical_id])
    assert late == aggregate_ray_attempts(capsules, expected_logical_ids=[logical_id])
    assert late.completeness == "complete"


def test_a_store_that_was_away_leaves_the_operation_named_as_missing(tmp_path: Path) -> None:
    store = tmp_path / "store"
    ran: list[int] = []

    @capture_task("task", data_dir=store)
    def task(n: int) -> int:
        ran.append(n)
        return n

    contexts = [new_invocation() for _ in range(3)]
    assert task(0, nova_context=contexts[0]) == 0
    store.rename(tmp_path / "away")
    store.write_text("not a directory")
    assert task(1, nova_context=contexts[1]) == 1  # the outage does not stop the work
    store.unlink()
    (tmp_path / "away").rename(store)
    assert task(2, nova_context=contexts[2]) == 2
    assert ran == [0, 1, 2]

    report = aggregate_ray_attempts(
        [d for d in store.iterdir() if d.is_dir()],
        expected_logical_ids=[c.logical_id for c in contexts],
    )
    assert report.completeness == "partial"
    assert report.missing_logical_ids == [contexts[1].logical_id]
    assert len(report.operations) == 2


def _claim(capsule: Path, **claims: Any) -> None:
    """Change what the Ray extension of *capsule* says, as whoever holds the files can."""
    path = capsule / "capsule.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest["extensions"][ray_attempts.EXTENSION_KEY].update(claims)
    path.write_text(yaml.safe_dump(manifest))


@pytest.mark.parametrize(
    "claims",
    [
        {"logical_id": "../../x"},
        {"logical_id": "A" * 100_000},
        {"logical_id": "\x1b[31mok"},
        {"logical_id": 7},
        {"parent_run_id": "../../x"},
        {"parent_run_id": None},
        {"logical_id_source": ["caller"]},
    ],
    ids=["path", "long", "control", "number", "parent-path", "parent-none", "source"],
)
def test_identifiers_of_another_form_are_refused(tmp_path: Path, claims: dict[str, Any]) -> None:
    _, capsules = _two_attempts(tmp_path)
    _claim(capsules[0], **claims)
    report = aggregate_ray_attempts(capsules[:1])
    assert [r.reason for r in report.rejected] == ["not_a_ray_attempt"]
    assert (report.operations, report.completeness) == ([], "partial")


def test_a_capsule_is_not_its_own_parent(tmp_path: Path) -> None:
    logical_id, capsules = _two_attempts(tmp_path)
    _claim(capsules[0], parent_run_id=capsules[0].name)
    report = aggregate_ray_attempts(capsules, expected_logical_ids=[logical_id])
    assert [r.name for r in report.rejected] == [capsules[0].name]
    assert report.completeness == "partial"


def test_only_a_seal_shows_that_a_claim_was_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guide says so: without a seal, a capsule can claim any operation."""
    monkeypatch.chdir(tmp_path)
    logical_id, capsules = _two_attempts(tmp_path / "store")
    wanted = new_invocation().logical_id
    sealed = Path(shutil.copytree(capsules[0], tmp_path / "sealed"))
    seal_in_place(sealed, tmp_path / "work")
    assert aggregate_ray_attempts([sealed]).operations[0].logical_id == logical_id

    _claim(capsules[0], logical_id=wanted)
    believed = aggregate_ray_attempts(capsules[:1], expected_logical_ids=[wanted])
    assert believed.completeness == "complete"

    _claim(sealed, logical_id=wanted)
    refused = aggregate_ray_attempts([sealed], expected_logical_ids=[wanted])
    assert [r.reason for r in refused.rejected] == ["invalid_seal"]
    assert refused.missing_logical_ids == [wanted]
    # A finished capsule with the same run id and other claims: neither is believed.
    other = Path(shutil.copytree(capsules[0], tmp_path / "other"))
    _claim(other, logical_id=logical_id)
    both = aggregate_ray_attempts([capsules[0], other], expected_logical_ids=[wanted])
    assert [c.run_id for c in both.conflicts] == [capsules[0].name]
    assert (both.operations, both.rejected, both.completeness) == ([], [], "partial")


def test_extension_key_matches_the_adapter_and_ray_is_not_imported() -> None:
    assert ray_attempts.EXTENSION_KEY == ray_core.EXTENSION_KEY
    source = Path(ray_attempts.__file__).read_text(encoding="utf-8")
    assert "import ray\n" not in source and 'import_module("ray")' not in source


def _ran(store: Path, *outcomes: BaseException | None) -> tuple[str, list[Path]]:
    """One logical operation, executed once for each outcome."""
    context = new_invocation()
    before = set(store.glob("*/capsule.yaml"))
    for outcome in outcomes:

        @capture_task("task", data_dir=store)
        def task(error: BaseException | None) -> None:
            if error is not None:
                raise error

        if outcome is None:
            task(outcome, nova_context=context)
        else:
            with pytest.raises(type(outcome)):
                task(outcome, nova_context=context)
    return context.logical_id, sorted(p.parent for p in set(store.glob("*/capsule.yaml")) - before)


@pytest.mark.parametrize(
    "outcomes, failed, repeated, without_success",
    [
        ((None,), 0, False, False),
        ((RuntimeError("boom"), None), 1, True, False),
        ((None, None), 0, True, False),
        ((RuntimeError("boom"),), 1, False, True),
        ((KeyboardInterrupt(),), 1, False, True),  # stopped: the capsule reads partial
        ((RuntimeError("boom"), KeyboardInterrupt()), 2, True, True),
    ],
    ids=["once", "failed-then-succeeded", "twice", "failed", "stopped", "never-succeeded"],
)
def test_a_complete_report_says_what_its_attempts_did(
    tmp_path: Path,
    outcomes: tuple[BaseException | None, ...],
    failed: int,
    repeated: bool,
    without_success: bool,
) -> None:
    logical_id, capsules = _ran(tmp_path / "store", *outcomes)

    report = aggregate_ray_attempts([*capsules, capsules[0]], expected_logical_ids=[logical_id])

    assert report.completeness == "complete"  # about what is there, not about how it ended
    assert report.not_successful == sorted(
        a.run_id for a in report.operations[0].attempts if a.status != "success"
    )
    assert len(report.not_successful or []) == failed
    assert report.repeated_logical_ids == ([logical_id] if repeated else [])
    assert report.logical_ids_without_success == ([logical_id] if without_success else [])
    assert report.attempts_observed == "lower_bound"


def test_a_report_without_the_attempt_fields_does_not_read_as_none_failed(tmp_path: Path) -> None:
    logical_id, capsules = _ran(tmp_path / "store", RuntimeError("boom"))
    data = json.loads(
        aggregate_ray_attempts(capsules, expected_logical_ids=[logical_id]).model_dump_json()
    )
    for key in ("not_successful", "repeated_logical_ids", "logical_ids_without_success"):
        del data[key]

    loaded = ray_attempts.RayAttemptReport.model_validate(data)

    assert loaded.not_successful is None
    assert loaded.repeated_logical_ids is None
    assert loaded.logical_ids_without_success is None
