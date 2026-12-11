# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""OrphanManager against hostile or corrupt spool manifests.

Run ids read from manifests were used as path components unchecked, so a
``parent_run_id`` or ``run_id`` of ``../x`` named a directory outside the spool.
One child whose ``capsule.json`` was a JSON list, or whose parent manifest was
corrupt, raised out of ``check_orphan_timeouts`` and stopped the scan for every
other child.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from helpers import make_child_manifest, make_parent_manifest, write_capsule

from novafabric.capsule.orphan import (
    OrphanManager,
    OrphanManifestError,
    orphan_placeholder_run_id,
)
from novafabric.capsule.ulid_util import new_ulid

_PAST = "2020-01-01T00:00:00+00:00"


def _orphan_child(spool: Path, parent_run_id: object) -> str:
    child_id = new_ulid()
    manifest = make_child_manifest(child_id, new_ulid(), new_ulid())
    manifest["parent_run_id"] = parent_run_id
    manifest["created_at"] = _PAST
    write_capsule(spool, child_id, manifest)
    return child_id


def _manager(spool: Path) -> OrphanManager:
    return OrphanManager(spool, pending_parent_timeout_s=0.001, clock_fn=time.time)


@pytest.mark.parametrize("bad", ["../escape", "../../etc", "not-a-ulid", 7, ["x"]])
def test_invalid_parent_run_id_is_skipped_and_the_scan_continues(
    tmp_path: Path, bad: object
) -> None:
    spool = tmp_path / "spool"
    _orphan_child(spool, bad)
    good_parent = new_ulid()
    _orphan_child(spool, good_parent)

    created = _manager(spool).check_orphan_timeouts()

    assert created == [good_parent]
    assert not (tmp_path / "escape").exists()


def test_child_manifest_that_is_a_list_does_not_abort_the_scan(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    (spool / new_ulid()).mkdir(parents=True)
    bad_dir = next(spool.iterdir())
    (bad_dir / "capsule.json").write_text("[1, 2]", encoding="utf-8")
    good_parent = new_ulid()
    _orphan_child(spool, good_parent)

    assert _manager(spool).check_orphan_timeouts() == [good_parent]


@pytest.mark.parametrize("parent_text", ["{not json", "[]", "\"str\""])
def test_corrupt_parent_manifest_skips_only_that_child(
    tmp_path: Path, parent_text: str
) -> None:
    spool = tmp_path / "spool"
    corrupt_parent = new_ulid()
    (spool / corrupt_parent).mkdir(parents=True)
    (spool / corrupt_parent / "capsule.json").write_text(parent_text, encoding="utf-8")
    _orphan_child(spool, corrupt_parent)
    good_parent = new_ulid()
    _orphan_child(spool, good_parent)

    created = _manager(spool).check_orphan_timeouts()

    assert created == [good_parent]
    assert not (spool / orphan_placeholder_run_id(corrupt_parent)).exists()


def test_replace_with_real_parent_refuses_a_path_run_id(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    spool.mkdir()
    manifest = make_parent_manifest("../outside", new_ulid(), children_expected=1)

    with pytest.raises(OrphanManifestError):
        OrphanManager(spool).replace_with_real_parent(manifest)

    assert not (tmp_path / "outside").exists()


def test_ensure_placeholder_refuses_a_path_parent_run_id(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "capsule.json").write_text('{"run_id": "x"}', encoding="utf-8")

    with pytest.raises(OrphanManifestError):
        OrphanManager(spool).ensure_placeholder("../outside")


def test_orphan_manifest_error_is_a_value_error() -> None:
    # Callers that already catch ValueError keep working.
    assert issubclass(OrphanManifestError, ValueError)


def test_valid_uuid7_parent_is_still_accepted(tmp_path: Path) -> None:
    from novafabric.capsule.ulid_util import new_uuid7

    spool = tmp_path / "spool"
    parent = new_uuid7()
    _orphan_child(spool, parent)

    assert _manager(spool).check_orphan_timeouts() == [parent]
