# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""check_timeout_and_finalize applies the fail mode the parent recorded.

It defaulted to ``fail_open`` and passed that to ``finalize``, so a parent
committed under ``NOVAFABRIC_FAIL_MODE=fail-closed`` with a missing child was
finalised PARTIALLY_COMPLETE instead of FAILED unless the caller repeated the
fail mode. A manifest that records no fail mode keeps the fail-open default.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import make_parent_manifest, write_capsule

from novafabric.capsule.schema import FailMode, ParentStatus
from novafabric.capsule.ulid_util import new_ulid
from novafabric.capsule.validator import DistributedCapsuleValidator


def _validator(tmp_path: Path, *, fail_mode: str | None) -> DistributedCapsuleValidator:
    spool = tmp_path / "spool"
    rid = new_ulid()
    manifest = make_parent_manifest(
        rid,
        new_ulid(),
        children_expected=4,
        children_arrived=3,
        pending_parent_timeout_s=1.0,
    )
    if fail_mode is None:
        del manifest["fail_mode"]
    else:
        manifest["fail_mode"] = fail_mode
    write_capsule(spool, rid, manifest)
    # Clock at 100 s, capsule "created" at 0 s: the 1 s timeout has elapsed.
    return DistributedCapsuleValidator(spool / rid, monotonic_time_fn=lambda: 100.0)


def test_recorded_fail_closed_is_applied_by_default(tmp_path: Path) -> None:
    validator = _validator(tmp_path, fail_mode="fail-closed")
    assert validator.check_timeout_and_finalize(0.0) == ParentStatus.FAILED.value


@pytest.mark.parametrize("recorded", ["fail-open", None, "bogus"])
def test_default_stays_fail_open_without_a_recorded_fail_closed(
    tmp_path: Path, recorded: str | None
) -> None:
    validator = _validator(tmp_path, fail_mode=recorded)
    assert (
        validator.check_timeout_and_finalize(0.0)
        == ParentStatus.PARTIALLY_COMPLETE.value
    )


def test_explicit_fail_mode_still_wins(tmp_path: Path) -> None:
    validator = _validator(tmp_path, fail_mode="fail-closed")
    assert (
        validator.check_timeout_and_finalize(0.0, fail_mode=FailMode.fail_open)
        == ParentStatus.PARTIALLY_COMPLETE.value
    )


def test_explicit_fail_closed_over_recorded_fail_open(tmp_path: Path) -> None:
    validator = _validator(tmp_path, fail_mode="fail-open")
    assert (
        validator.check_timeout_and_finalize(0.0, fail_mode="fail-closed")
        == ParentStatus.FAILED.value
    )


def test_timeout_not_elapsed_is_still_no_transition(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    rid = new_ulid()
    manifest = make_parent_manifest(
        rid, new_ulid(), children_expected=4, children_arrived=3, fail_mode="fail-closed"
    )
    write_capsule(spool, rid, manifest)
    validator = DistributedCapsuleValidator(spool / rid, monotonic_time_fn=lambda: 10.0)
    assert validator.check_timeout_and_finalize(0.0) is None
