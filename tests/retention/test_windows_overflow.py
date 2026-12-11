# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Out-of-range retention windows and timestamps never crash the sweep (ADR-0134).

``created_at + window`` past ``datetime.max`` used to raise ``OverflowError`` out of
``compute_due_at``, aborting ``nova retention plan``/``apply``/``status`` for the
whole registry; a duration past ``timedelta``'s limit escaped the binding
validator as a raw ``OverflowError`` instead of a malformed-binding error.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from novafabric.retention.models import RetentionBinding, SweepItem
from novafabric.retention.sweep import HoldContext, enumerate_capsules, load_bindings, plan_sweep
from novafabric.retention.windows import (
    NEVER_DUE,
    WindowParseError,
    compute_due_at,
    is_due,
    parse_iso_duration,
    parse_window,
)

NOW = datetime(2026, 7, 1, tzinfo=timezone.utc)
CREATED = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _binding(window: str, **match: object) -> RetentionBinding:
    return RetentionBinding.model_validate(
        {"id": "b1", "match": match or {"tag": "trade"}, "window": window, "action": "purge"}
    )


# ---------------------------------------------------------------------------
# compute_due_at: past datetime.max means never due
# ---------------------------------------------------------------------------


def test_long_window_is_never_due_instead_of_overflowing() -> None:
    # 10000 years after 2026 is past year 9999.
    assert compute_due_at("P10000Y", CREATED) == NEVER_DUE
    assert not is_due("P10000Y", CREATED, NOW)


def test_far_future_created_at_is_never_due() -> None:
    created = datetime(9999, 12, 31, 12, tzinfo=timezone.utc)
    assert compute_due_at("P1D", created) == NEVER_DUE
    assert not is_due("P1D", created, NOW)


def test_offset_created_at_that_overflows_in_utc_is_never_due() -> None:
    # Representable with its offset, past datetime.max once converted to UTC.
    created = datetime(9999, 12, 31, 23, tzinfo=timezone(timedelta(hours=-5)))
    assert compute_due_at("PT1S", created) == NEVER_DUE


def test_in_range_window_unchanged() -> None:
    assert compute_due_at("P30D", CREATED) == CREATED + timedelta(days=30)
    # The last representable due date is still computed, not clamped.
    created = datetime(9999, 12, 30, tzinfo=timezone.utc)
    assert compute_due_at("P1D", created) == datetime(9999, 12, 31, tzinfo=timezone.utc)
    assert compute_due_at("P1D", created) != NEVER_DUE


def test_never_due_is_aware_utc() -> None:
    assert NEVER_DUE.tzinfo is timezone.utc
    assert NEVER_DUE > NOW


# ---------------------------------------------------------------------------
# parse_iso_duration: beyond timedelta is a WindowParseError
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "P3000000Y",  # 1.095e9 days > timedelta's 999,999,999-day limit
        "P1000000000D",
        "PT99999999999999999999H",
        "P" + "9" * 5000 + "D",  # beyond int()'s digit limit
    ],
)
def test_out_of_range_duration_is_a_parse_error(value: str) -> None:
    with pytest.raises(WindowParseError, match="out of range"):
        parse_iso_duration(value)
    with pytest.raises(WindowParseError):
        parse_window(value)


def test_out_of_range_message_is_bounded() -> None:
    with pytest.raises(WindowParseError) as info:
        parse_iso_duration("P" + "9" * 5000 + "D")
    assert len(str(info.value)) < 200


def test_largest_valid_duration_still_parses() -> None:
    assert parse_iso_duration("P999999999D") == timedelta(days=999_999_999)


def test_empty_and_malformed_still_report_their_own_error() -> None:
    with pytest.raises(WindowParseError, match="invalid"):
        parse_iso_duration("P")
    with pytest.raises(WindowParseError, match="invalid"):
        parse_iso_duration("30D")


# ---------------------------------------------------------------------------
# Through the models and the planner
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["window", "age"])
def test_out_of_range_binding_is_a_validation_error(field: str) -> None:
    data: dict[str, object] = {
        "id": "b1",
        "match": {"tag": "trade"},
        "window": "P30D",
        "action": "purge",
    }
    if field == "window":
        data["window"] = "P3000000Y"
    else:
        data["match"] = {"age": "P3000000Y"}
    with pytest.raises(ValidationError):
        RetentionBinding.model_validate(data)


def test_load_bindings_reports_out_of_range_window_as_malformed(tmp_path: Path) -> None:
    policy = tmp_path / "retention-policy.yaml"
    policy.write_text(
        "bindings:\n"
        "  - id: forever\n"
        "    match: {tag: trade}\n"
        "    window: P3000000Y\n"
        "    action: purge\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="malformed retention binding"):
        load_bindings(policy)


def test_plan_with_overflowing_window_plans_nothing_and_keeps_going() -> None:
    old = SweepItem.model_validate(
        {"item_id": "cap-old", "created_at": NOW - timedelta(days=400), "tags": {"trade"}}
    )
    plan = plan_sweep([old], [_binding("P10000Y")], HoldContext(), now=NOW)
    assert plan == []


def test_one_far_future_capsule_does_not_abort_the_plan() -> None:
    bad = SweepItem.model_validate(
        {
            "item_id": "cap-future",
            "created_at": datetime(9999, 12, 31, 12, tzinfo=timezone.utc),
            "tags": {"trade"},
        }
    )
    good = SweepItem.model_validate(
        {"item_id": "cap-old", "created_at": NOW - timedelta(days=400), "tags": {"trade"}}
    )
    plan = plan_sweep([bad, good], [_binding("P90D")], HoldContext(), now=NOW)
    assert [d.item.item_id for d in plan] == ["cap-old"]


def test_age_predicate_overflow_does_not_match(tmp_path: Path) -> None:
    run = tmp_path / "run-future"
    run.mkdir()
    (run / "capsule.json").write_text(
        json.dumps({"run_id": "run-future", "created_at": "9999-12-31T12:00:00Z"}),
        encoding="utf-8",
    )
    items = enumerate_capsules(tmp_path)
    assert [i.item_id for i in items] == ["run-future"]
    binding = _binding("P1D", age="P1D")
    assert plan_sweep(items, [binding], HoldContext(), now=NOW) == []
