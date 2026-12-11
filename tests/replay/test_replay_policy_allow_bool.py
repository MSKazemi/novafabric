# Copyright 2024 NovaFabric Contributors
# SPDX-License-Identifier: Apache-2.0
"""A ``replay.yaml`` override whose ``allow`` is not a boolean is refused (A60).

``load_tool_overrides`` used to skip ``allow: "false"`` silently: the deny the
author meant was dropped, so under ``--permissive`` plus the ladder flag the tool
could run live. It now raises ``ReplayPolicyMalformedError`` (a
``CapsuleRequiredFileError``: ``nova`` prints one ``error:`` line and exits 2),
names the entry and its tool, never the value, and loads nothing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric._capsule_fs import CapsuleEntryError, CapsuleRequiredFileError
from novafabric.replay._flags import ReplayFlags
from novafabric.replay._policy import (
    PolicyEvaluator,
    ReplayPolicyMalformedError,
    load_tool_overrides,
)


def _policy(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"schema_version": "0.1.0", "tool_overrides": list(entries)}


def test_boolean_allow_still_loads() -> None:
    table = load_tool_overrides(_policy(
        {"tool_name": "send_email", "allow": False},
        {"tool_name": "lookup", "allow": True},
    ))
    assert {n: o.allow for n, o in table.items()} == {"send_email": False, "lookup": True}


def test_null_allow_counts_as_unset_and_legacy_action_still_reads() -> None:
    table = load_tool_overrides(_policy({"tool_name": "a", "allow": None, "action": "refuse"}))
    assert table["a"].allow is False


@pytest.mark.parametrize("bad", ["false", "no", 0, 1, "true", [False], {"v": False}])
def test_non_boolean_allow_is_refused(bad: Any) -> None:
    with pytest.raises(ReplayPolicyMalformedError) as info:
        load_tool_overrides(_policy(
            {"tool_name": "lookup", "allow": True},
            {"tool_name": "send_email", "allow": bad},
        ))
    message = str(info.value)
    assert "tool_overrides[1]" in message
    assert "'send_email'" in message
    assert type(bad).__name__ in message
    assert info.value.rel == "replay.yaml"


def test_refusal_never_quotes_the_value() -> None:
    marker = "deny-please-SECRET-LOOKING-VALUE"
    with pytest.raises(ReplayPolicyMalformedError) as info:
        load_tool_overrides(_policy({"tool_name": "t", "allow": marker}))
    assert marker not in str(info.value)
    assert marker not in info.value.reason


def test_refusal_is_a_capsule_entry_error() -> None:
    # The root `nova` group turns every CapsuleEntryError into exit 2.
    assert issubclass(ReplayPolicyMalformedError, CapsuleRequiredFileError)
    assert issubclass(ReplayPolicyMalformedError, CapsuleEntryError)


def test_long_tool_name_is_truncated_in_the_message() -> None:
    name = "x" * 500
    with pytest.raises(ReplayPolicyMalformedError) as info:
        load_tool_overrides(_policy({"tool_name": name, "allow": "false"}))
    assert name not in str(info.value)
    assert "x" * 120 in str(info.value)


def test_evaluator_refuses_rather_than_dropping_the_deny() -> None:
    with pytest.raises(ReplayPolicyMalformedError):
        PolicyEvaluator(
            _policy({"tool_name": "send_email", "allow": "false"}),
            ReplayFlags(mode="mocked", permissive=True, allow_unknown_mutation=True),
        )


@pytest.mark.parametrize("bad", ["mock", "deny", "Refuse", False, 0, ["refuse"]])
def test_unknown_action_is_refused(bad: Any) -> None:
    # A71: `action: mock` may be a deny its author meant; dropping it was fail-open.
    with pytest.raises(ReplayPolicyMalformedError) as info:
        load_tool_overrides(_policy(
            {"tool_name": "lookup", "action": "replay"},
            {"tool_name": "send_email", "action": bad},
        ))
    message = str(info.value)
    assert "tool_overrides[1]" in message
    assert "'send_email'" in message
    assert "action is neither replay nor refuse" in message
    assert type(bad).__name__ in message


def test_unknown_action_never_quotes_the_value() -> None:
    marker = "mock-SECRET-LOOKING-ACTION"
    with pytest.raises(ReplayPolicyMalformedError) as info:
        load_tool_overrides(_policy({"tool_name": "t", "action": marker}))
    assert marker not in str(info.value)
    assert marker not in info.value.reason


def test_boolean_allow_wins_over_an_unknown_action() -> None:
    table = load_tool_overrides(_policy({"tool_name": "t", "allow": False, "action": "mock"}))
    assert table["t"].allow is False


@pytest.mark.parametrize("entry", [
    {"tool_name": "t"},
    {"tool_name": "t", "action": None},
    {"tool_name": "t", "action": ""},
    {"tool_name": "t", "allow": None},
])
def test_entry_with_no_decision_is_still_ignored(entry: dict[str, Any]) -> None:
    # It states no decision, so it denies nothing: ignoring it drops no deny.
    assert load_tool_overrides(_policy(entry)) == {}


def test_no_overrides_is_unchanged() -> None:
    assert load_tool_overrides({}) == {}
    assert load_tool_overrides({"tool_overrides": None}) == {}


def test_cli_dry_run_exits_2_with_one_error_line(tmp_path: Path) -> None:
    from novafabric.cli.main import app

    capsule = tmp_path / "run-policy-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(
        yaml.dump({"run_id": "run-policy-1", "command": ["python", "agent.py"]})
    )
    (capsule / "model-calls.jsonl").write_text("")
    (capsule / "tool-calls.jsonl").write_text(
        json.dumps({"tool_call_id": "t1", "tool_name": "send_email", "transport": "mcp"}) + "\n"
    )
    (capsule / "replay.yaml").write_text(yaml.dump(_policy(
        {"tool_name": "send_email", "allow": "false"},
    )))
    result = CliRunner().invoke(
        app, ["replay", str(capsule), "--dry-run", "--output-dir", str(tmp_path / "out")],
    )
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2, result.output
    assert "replay.yaml is present but cannot be used" in result.output
    assert not (tmp_path / "out").exists()
