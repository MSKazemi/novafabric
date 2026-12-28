# Copyright 2024 NovaFabric Contributors
# SPDX-License-Identifier: Apache-2.0
"""Attack review of the A60/A71 ``replay.yaml`` refusals.

Three holes the first fix left:

1. A tool named twice: a later ``allow: true`` replaced an earlier
   ``allow: false`` (the last entry won), although the docs say a restriction
   from ``replay.yaml`` always holds.
2. ``tool_overrides`` written as a mapping (``{send_email: {allow: false}}``) was
   iterated by its keys, every key skipped as "not a mapping", and every deny
   dropped; an entry with ``allow: false`` and no string ``tool_name`` was
   skipped the same way.
3. A26: the refusal fired in every mode, so a read-only capsule check
   (``forensic``, ``semantic``, ``exact``) of a stored capsule failed. Only
   ``mocked`` enforces overrides; the others now load none and name why.
"""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.replay._flags import ReplayFlags
from novafabric.replay._policy import (
    PolicyEvaluator,
    ReplayPolicyMalformedError,
    load_tool_overrides,
)


def _policy(raw: Any) -> dict[str, Any]:
    return {"schema_version": "0.1.0", "tool_overrides": raw}


# ── 1. duplicates: the deny holds ────────────────────────────────────────────


def test_later_allow_never_lifts_an_earlier_deny() -> None:
    table = load_tool_overrides(_policy([
        {"tool_name": "send_email", "allow": False, "rationale": "never"},
        {"tool_name": "send_email", "allow": True},
    ]))
    assert table["send_email"].allow is False
    assert table["send_email"].rationale == "never"


def test_later_deny_replaces_an_earlier_allow() -> None:
    table = load_tool_overrides(_policy([
        {"tool_name": "send_email", "allow": True},
        {"tool_name": "send_email", "action": "refuse"},
    ]))
    assert table["send_email"].allow is False


def test_duplicate_deny_is_enforced_in_the_replayed_process_table() -> None:
    ev = PolicyEvaluator(_policy([
        {"tool_name": "t", "allow": False},
        {"tool_name": "t", "allow": True},
    ]), ReplayFlags(mode="mocked"))
    assert ev.tool_policy_table() == {"overrides": {"t": {"allow": False}}}
    assert ev.has_deny_override()


# ── 2. shapes that used to drop every deny ───────────────────────────────────


@pytest.mark.parametrize("raw", [
    {"send_email": {"allow": False}},
    "send_email",
    7,
])
def test_non_list_tool_overrides_is_refused(raw: Any) -> None:
    with pytest.raises(ReplayPolicyMalformedError) as info:
        load_tool_overrides(_policy(raw))
    assert "tool_overrides is not a list" in str(info.value)
    assert type(raw).__name__ in str(info.value)


@pytest.mark.parametrize("raw", [None, [], {}, ""])
def test_empty_tool_overrides_is_still_nothing(raw: Any) -> None:
    assert load_tool_overrides(_policy(raw)) == {}


@pytest.mark.parametrize("entry", [
    {"allow": False},
    {"tool_name": 7, "allow": False},
    {"tool_name": "", "action": "refuse"},
    {"tool_name": None, "allow": "false"},
])
def test_decision_without_a_tool_name_is_refused(entry: dict[str, Any]) -> None:
    with pytest.raises(ReplayPolicyMalformedError) as info:
        load_tool_overrides(_policy([entry]))
    assert "tool_overrides[0] states a decision but has no tool_name" in str(info.value)


@pytest.mark.parametrize("entry", [{"tool_name": 7}, {"rationale": "x"}, "send_email", 3])
def test_entry_with_no_decision_and_no_name_is_still_ignored(entry: Any) -> None:
    assert load_tool_overrides(_policy([entry])) == {}


# ── 3. A26: a capsule check stays readable ───────────────────────────────────

_BAD = _policy([{"tool_name": "send_email", "allow": "false"}])


@pytest.mark.parametrize("mode", ["mocked", "intervention"])
def test_a_mode_that_runs_the_workload_refuses_a_malformed_file(mode: str) -> None:
    with pytest.raises(ReplayPolicyMalformedError):
        PolicyEvaluator(_BAD, ReplayFlags(mode=mode))  # type: ignore[arg-type]


@pytest.mark.parametrize("mode", ["forensic", "semantic", "exact"])
def test_non_enforcing_modes_load_nothing_and_name_why(mode: str) -> None:
    ev = PolicyEvaluator(_BAD, ReplayFlags(mode=mode))  # type: ignore[arg-type]
    assert ev.overrides == {}
    assert ev.overrides_error is not None
    assert "allow is not a boolean" in ev.overrides_error
    assert "'send_email'" in ev.overrides_error
    report = ev.dry_run_report([{"tool_call_id": "1", "tool_name": "send_email",
                                 "mutation_class": "non-idempotent-write"}])
    assert "replay.yaml tool_overrides not loaded" in report
    assert "--mode mocked refuses this capsule" in report


def test_non_enforcing_mode_with_a_good_file_has_no_error() -> None:
    ev = PolicyEvaluator(_policy([{"tool_name": "t", "allow": False}]),
                         ReplayFlags(mode="forensic"))
    assert ev.overrides_error is None
    assert ev.overrides["t"].allow is False
    assert "not loaded" not in ev.dry_run_report([])
