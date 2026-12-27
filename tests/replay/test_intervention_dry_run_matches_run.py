"""``--mode intervention --dry-run`` says what the real intervention does.

Intervention intercepts no tool (ADR-0300), so neither ``replay.yaml`` nor the
``--allow-*`` flags decide whether a body runs. An ``allow: false`` therefore
cannot be held, and a strict intervention refuses to start on it. "Ran" is read
from a file the tool body writes, never from a counter.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.replay import ReplayEngine, ReplayFlags
from novafabric.replay._result import ReplayResult

AGENT = """
import os
from novafabric.capture import record


@record.tool(mutation_class="external-side-effect")
def wipe(target):
    with open(os.environ["AGENT_SIDE"], "a") as fh:
        fh.write(target + "\\n")
    return "wiped"


wipe("table-x")
"""

DENY = [{"tool_name": "wipe", "allow": False}]
#: A deny naming a tool the capsule never recorded: the re-run may still call it.
DENY_UNRECORDED = [{"tool_name": "drop", "allow": False}]


class Case:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.side = root / "side.log"
        self.replays = root / "replays"

    def capsule(self, overrides: Any, *, command: bool = True) -> Path:
        agent = self.root / "agent.py"
        agent.write_text(AGENT)
        cap = self.root / "capsule"
        cap.mkdir(exist_ok=True)
        manifest: dict[str, Any] = {"run_id": "run-intervention-dry"}
        if command:
            manifest["command"] = [sys.executable, str(agent)]
        (cap / "capsule.yaml").write_text(json.dumps(manifest))
        (cap / "tool-calls.jsonl").write_text(json.dumps({
            "tool_call_id": "t0", "tool_name": "wipe", "transport": "python",
            "mutation_class": "external-side-effect", "arguments": {"target": "table-x"},
        }) + "\n")
        if overrides is not None:
            (cap / "replay.yaml").write_text(yaml.safe_dump({"tool_overrides": overrides}))
        return cap

    def replay(self, cap: Path, *, dry_run: bool, permissive: bool = False) -> ReplayResult:
        spec = self.root / "spec.yaml"
        spec.write_text(yaml.safe_dump({
            "target": {"stream": "tool-calls", "event_index": 0},
            "replace_tool_result": "x",
        }))
        flags = ReplayFlags(
            mode="intervention", intervention_file=spec,
            dry_run=dry_run, permissive=permissive,
        )
        return ReplayEngine(capsule_dir=cap, flags=flags, base_dir=self.replays).run()

    def report(self, result: ReplayResult) -> str:
        return (self.replays / result.replay_id / "dry_run_report.txt").read_text()


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Case:
    made = Case(tmp_path)
    monkeypatch.setenv("AGENT_SIDE", str(made.side))
    return made


@pytest.mark.parametrize(
    ("overrides", "permissive"),
    [(None, False), (None, True), ([{"tool_name": "wipe", "allow": True}], False), (DENY, True)],
)
def test_a_tool_the_run_executes_is_reported_live(
    case: Case, overrides: Any, permissive: bool
) -> None:
    cap = case.capsule(overrides)
    dry = case.replay(cap, dry_run=True, permissive=permissive)
    report = case.report(dry)
    assert "[LIVE" in report
    assert "[DENY" not in report
    assert "do not apply" in report
    assert dry.error is None
    assert not case.side.exists()  # a dry run executes nothing

    real = case.replay(cap, dry_run=False, permissive=permissive)
    assert real.status == "success", real.error
    assert case.side.read_text() == "table-x\n"


@pytest.mark.parametrize("overrides", [DENY, DENY_UNRECORDED])
def test_an_allow_false_stops_a_strict_intervention_and_its_dry_run(
    case: Case, overrides: Any
) -> None:
    cap = case.capsule(overrides)
    dry = case.replay(cap, dry_run=True)
    report = case.report(dry)
    assert report.startswith("REFUSED:")
    assert "[LIVE" not in report

    real = case.replay(cap, dry_run=False)
    assert real.status == "aborted"
    assert dry.error is not None and real.error == dry.error
    assert real.error["type"] == "ToolOverrideUnenforceable"
    assert not case.side.exists()


def test_permissive_runs_a_denied_tool_and_says_so_both_times(case: Case) -> None:
    cap = case.capsule(DENY)
    assert case.report(case.replay(cap, dry_run=True, permissive=True)).startswith(
        "WARNING (override_unenforceable, --permissive):"
    )
    real = case.replay(cap, dry_run=False, permissive=True)
    assert any("override_unenforceable" in w["message"] for w in real.env_warnings)
    assert case.side.read_text() == "table-x\n"


def test_without_a_command_the_dry_run_says_no_tool_runs(case: Case) -> None:
    cap = case.capsule(DENY, command=False)
    dry = case.replay(cap, dry_run=True)
    report = case.report(dry)
    assert "[NOT RUN]" in report
    assert "[LIVE" not in report and "[DENY" not in report
    assert dry.error is None
    real = case.replay(cap, dry_run=False)
    assert real.status == "success"
    assert not case.side.exists()


def test_an_unreadable_override_stops_an_intervention(case: Case) -> None:
    cap = case.capsule([{"tool_name": "wipe", "allow": "false"}])
    from novafabric.replay._policy import ReplayPolicyMalformedError

    for dry_run in (True, False):
        with pytest.raises(ReplayPolicyMalformedError):
            case.replay(cap, dry_run=dry_run)
    assert not case.side.exists()
