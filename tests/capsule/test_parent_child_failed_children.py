# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""FR-05 and duplicate arrivals in ParentCapsuleTracker.

``register_child_arrival`` used to ignore ``child_status`` and count every call,
so under ``fail-closed`` a parent whose children all FAILED finalised COMPLETE,
and one child registered twice stood in for a child that never arrived.
``finalize`` also ignored the ``fail_mode`` the manifest recorded from
``NOVAFABRIC_FAIL_MODE`` unless the caller repeated it.
"""

from __future__ import annotations

from pathlib import Path

from helpers import make_parent_manifest, write_capsule

from novafabric.capsule.schema import FailMode, ParentStatus
from novafabric.capsule.ulid_util import new_ulid
from novafabric.capsule.validator import validate_capsule_json
from novafabric.capsule.writer import ParentCapsuleTracker


def _tracker(
    tmp_path: Path, *, expected: int | None, fail_mode: str = "fail-open"
) -> ParentCapsuleTracker:
    spool = tmp_path / "spool"
    rid = new_ulid()
    manifest = make_parent_manifest(
        rid, new_ulid(), children_expected=expected, children_arrived=0, fail_mode=fail_mode
    )
    write_capsule(spool, rid, manifest)
    return ParentCapsuleTracker(spool / rid)


def test_fail_closed_failed_child_fails_a_fully_arrived_parent(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, expected=2)
    tracker.register_child_arrival("child_a", child_status="COMPLETE")
    tracker.register_child_arrival("child_b", child_status="FAILED")

    new_status, updated = tracker.finalize(fail_mode=FailMode.fail_closed)

    assert new_status == ParentStatus.FAILED.value
    assert updated["children_failed_ids"] == ["child_b"]


def test_fail_closed_failed_child_fails_a_dynamic_world_parent(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, expected=None)
    tracker.register_child_arrival("child_a", child_status="FAILED")

    new_status, _ = tracker.finalize(fail_mode=FailMode.fail_closed)

    assert new_status == ParentStatus.FAILED.value


def test_fail_open_keeps_the_count_based_status(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, expected=2)
    tracker.register_child_arrival("child_a", child_status="COMPLETE")
    tracker.register_child_arrival("child_b", child_status="FAILED")

    new_status, updated = tracker.finalize(fail_mode=FailMode.fail_open)

    assert new_status == ParentStatus.COMPLETE.value
    assert updated["children_failed_ids"] == ["child_b"]


def test_partially_complete_child_counts_as_failed(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, expected=1)
    tracker.register_child_arrival("child_a", child_status="PARTIALLY_COMPLETE")

    new_status, _ = tracker.finalize(fail_mode=FailMode.fail_closed)

    assert new_status == ParentStatus.FAILED.value


def test_all_children_complete_under_fail_closed_is_complete(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, expected=2)
    tracker.register_child_arrival("child_a")
    tracker.register_child_arrival("child_b")

    new_status, updated = tracker.finalize(fail_mode=FailMode.fail_closed)

    assert new_status == ParentStatus.COMPLETE.value
    assert updated["children_failed_ids"] == []


def test_finalize_without_fail_mode_uses_the_recorded_one(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, expected=1, fail_mode="fail-closed")
    tracker.register_child_arrival("child_a", child_status="FAILED")

    new_status, _ = tracker.finalize()

    assert new_status == ParentStatus.FAILED.value


def test_finalize_without_fail_mode_and_none_recorded_is_fail_open(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    rid = new_ulid()
    manifest = make_parent_manifest(rid, new_ulid(), children_expected=1, children_arrived=0)
    del manifest["fail_mode"]
    write_capsule(spool, rid, manifest)
    tracker = ParentCapsuleTracker(spool / rid)
    tracker.register_child_arrival("child_a", child_status="FAILED")

    new_status, _ = tracker.finalize()

    assert new_status == ParentStatus.COMPLETE.value


def test_duplicate_arrival_does_not_stand_in_for_a_missing_child(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, expected=2)
    tracker.register_child_arrival("child_a")
    updated = tracker.register_child_arrival("child_a")  # retried upload

    assert updated["children_arrived"] == 1
    assert updated["children_arrived_ids"] == ["child_a"]

    new_status, _ = tracker.finalize(fail_mode=FailMode.fail_open)
    assert new_status == ParentStatus.PARTIALLY_COMPLETE.value


def test_failed_retry_of_an_arrived_child_is_still_recorded(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, expected=1)
    tracker.register_child_arrival("child_a", child_status="COMPLETE")
    updated = tracker.register_child_arrival("child_a", child_status="FAILED")

    assert updated["children_arrived"] == 1
    assert updated["children_failed_ids"] == ["child_a"]


def test_tracked_manifest_still_validates(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, expected=2)
    tracker.register_child_arrival("child_a")
    tracker.register_child_arrival("child_b", child_status="FAILED")
    _, updated = tracker.finalize(fail_mode=FailMode.fail_closed)

    validate_capsule_json(updated)
