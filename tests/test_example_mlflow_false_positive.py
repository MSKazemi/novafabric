"""A detector's false positive: an MLflow issue that names a healthy run among the bad one.

The issue is made by hand to stand for a detector's output; no detector and no model is
asked. MLflow is simulated (no package, server or network), while capture, replay, the
seals, the live check's trace following and the example's ``check.py`` are the real code.

"Not reproduced" means that the recorded run and its old-code replay meet the
expectation. It says the detector was wrong, or the expectation is, or the failure
depends on something that was not recorded; only a person can tell which.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

pytestmark = pytest.mark.xdist_group("example-mlflow-false-positive")

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "mlflow-trace-to-fix"
SCHEMA = EXAMPLE / "no-second-refund.schema.json"

#: Text of the issue, which MLflow also puts on each trace it names. Nothing may copy it.
ISSUE_TEXT = ("CANARY-ISSUE-NAME", "CANARY-ISSUE-DESCRIPTION")

#: The issue's traces: a run of the buggy agent, a run of a correct one, a trace in no run.
BAD, HEALTHY, LOOSE = "tr-bad", "tr-healthy", "tr-no-run"

#: What the live check answers when a run's tag and its saved link receipt disagree.
CONFLICT = "link conflict"


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"false_positive_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _digests(capsule: Path) -> dict[str, str]:
    return {
        str(path.relative_to(capsule)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in capsule.rglob("*")
        if path.is_file()
    }


class _Investigation:
    """Two captured, sealed and linked runs, and what one issue leads to."""

    def __init__(self, out: Path) -> None:
        from novafabric.interop.mlflow_link import check_link, link_run

        simulated = _load(ROOT / "examples" / "mlflow-demo" / "simulated_mlflow.py", "mlflow")

        class Recording(simulated.SimulatedMlflow):  # type: ignore[name-defined, misc]
            def __init__(self) -> None:
                super().__init__()
                self.calls: list[str] = []

            def _reach(self) -> None:  # every client method passes through here
                self.calls.append(sys._getframe(1).f_code.co_name)

        self.out = out
        self.env = _load(EXAMPLE / "run.py", "run").isolated_env(out)
        self._nova("seal", "init")

        fixed = (EXAMPLE / "agent_fixed.py").read_text(encoding="utf-8")
        owed = 'order["paid_cents"] - order["refunded_cents"]'
        assert fixed.count(owed) == 1
        changed = out / "agent_changed.py"  # a "fix" for the run that has no bug
        changed.write_text(fixed.replace(owed, f"max(0, {owed})"), encoding="utf-8")
        #: The code that ran, and the code offered as its fix.
        self.code = {
            BAD: (EXAMPLE / "agent.py", EXAMPLE / "agent_fixed.py"),
            HEALTHY: (EXAMPLE / "agent_fixed.py", changed),
        }

        self.client = Recording()
        self.capsules: dict[str, Path] = {}
        self.runs: dict[str, str] = {}
        links: dict[str, Any] = {}
        for trace_id, (source, _) in self.code.items():
            program = out / trace_id / "agent.py"  # a replay starts this same path
            self.capsules[trace_id] = self._made(
                trace_id, source, "recorded", "capture", "--", sys.executable, str(program)
            )
            run_id = self.runs[trace_id] = self.client.add_run()
            links[run_id] = link_run(
                self.capsules[trace_id], run_id, client=self.client, dry_run=False
            )
            assert links[run_id].status == "published"

        name, description = ISSUE_TEXT
        marked = [{"issue": {"issue_name": name}, "rationale": description}]
        traces = {
            trace_id: {
                "trace_metadata": {"mlflow.sourceRun": run_id} if run_id else {},
                "assessments": marked,
            }
            for trace_id, run_id in (*self.runs.items(), (LOOSE, None))
        }

        def ask(action: str, receipt: Any, capsule: Path, _url: str) -> dict[str, Any]:
            assert action == "check_link"
            return check_link(receipt, capsule, client=self.client).model_dump()

        #: The parts of the live check's running MLflow that following a trace uses.
        self.live = SimpleNamespace(
            trace=lambda trace_id: {"trace_info": traces[trace_id]},
            nova_tags=lambda run_id: dict(self.client.get_run(run_id).data.tags),
            capsules=self.capsules,
            nova=ask,
            relay=SimpleNamespace(url="simulated"),
        )
        self.links = links
        self.follow_trace = _load(ROOT / "integrations" / "mlflow" / "live" / "check.py", "live")

    def _nova(self, *command: str) -> None:
        done = subprocess.run(
            [sys.executable, "-m", "novafabric.cli.main", *command],
            env={**self.env, "NOVA_CAPTURE_LEVEL": "forensic"},  # a replay needs tool results
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr

    def _made(self, trace_id: str, source: Path, into: str, *command: str) -> Path:
        """The capsule that *command* makes with *source* lying where the program is."""
        folder = self.out / trace_id
        folder.mkdir(exist_ok=True)
        shutil.copy(source, folder / "agent.py")
        self._nova(command[0], "--output-dir", str(folder / into), *command[1:])
        (manifest,) = (folder / into).glob("*/capsule.yaml")
        return manifest.parent

    def follow(self, trace_id: str) -> str | Path:
        led: str | Path = self.follow_trace._follow(self.live, trace_id, self.links)
        return led

    def investigate(self, trace_id: str) -> dict[str, Any]:
        """Follow the trace; replay and check only what it really leads to."""
        led = self.follow(trace_id)
        if isinstance(led, str):
            return {"result": led}
        source, fix = self.code[trace_id]
        replay = ("replay", str(led), "--mode", "mocked")
        before = self._made(trace_id, source, "before", *replay)
        after = self._made(trace_id, fix, "after", *replay)
        done = subprocess.run(
            [sys.executable, str(EXAMPLE / "check.py"), str(led), str(before), str(after),
             "--before-source", str(source), "--after-source", str(fix),
             "--schema", str(SCHEMA)],
            env=self.env, capture_output=True, text=True, timeout=300, check=False,
        )  # fmt: skip
        assert done.returncode in (0, 1), done.stderr
        checks = json.loads(done.stdout)["checks"]
        assert len(checks) == 8
        return {
            "result": "linked",
            "capsule": led,
            "replays": (before, after),
            "exit_code": done.returncode,
            "failed": {name for name, held in checks.items() if not held},
            "printed": done.stdout + done.stderr,
        }


@pytest.fixture(scope="module")
def flow(tmp_path_factory: pytest.TempPathFactory) -> _Investigation:
    return _Investigation(tmp_path_factory.mktemp("false-positive").resolve())


@pytest.fixture(scope="module")
def issue(flow: _Investigation) -> dict[str, Any]:
    """Every trace of the one issue, and what investigating them did."""
    recorded = {path: _digests(path) for path in flow.capsules.values()}
    flow.client.calls.clear()
    traces = {trace_id: flow.investigate(trace_id) for trace_id in (BAD, HEALTHY, LOOSE)}
    return {"traces": traces, "calls": list(flow.client.calls), "recorded": recorded}


def test_each_trace_ends_in_one_result_and_leads_to_its_own_capsule(
    flow: _Investigation, issue: dict[str, Any]
) -> None:
    traces = issue["traces"]
    assert {trace_id: found["result"] for trace_id, found in traces.items()} == {
        BAD: "linked",
        HEALTHY: "linked",
        LOOSE: "no run",
    }
    assert traces[BAD]["capsule"] == flow.capsules[BAD]
    assert traces[HEALTHY]["capsule"] == flow.capsules[HEALTHY]


def test_the_bad_run_is_reproduced_and_its_fix_holds(issue: dict[str, Any]) -> None:
    bad = issue["traces"][BAD]
    assert (bad["exit_code"], bad["failed"]) == (0, set())


def test_the_healthy_run_is_not_reproduced_and_changed_code_is_no_fix(
    issue: dict[str, Any],
) -> None:
    """The changed code did run and its answer meets the expectation: still no fix."""
    healthy = issue["traces"][HEALTHY]
    assert healthy["exit_code"] == 1
    assert healthy["failed"] == {"recorded_run_fails", "before_repeats_the_failure"}


def test_the_refusal_comes_from_the_expectation(
    flow: _Investigation, issue: dict[str, Any]
) -> None:
    """Under one that everything fails, the healthy run would read as reproduced."""
    healthy = issue["traces"][HEALTHY]
    before, after = healthy["replays"]
    source, fix = flow.code[HEALTHY]
    module = _load(EXAMPLE / "check.py", "check")
    module._seal_ok = lambda capsule: True  # the seals were checked by the run above
    checks = module.check(
        healthy["capsule"],
        before,
        after,
        before_source=source,
        after_source=fix,
        schema={"type": "string"},
    )["checks"]
    assert {name for name, held in checks.items() if not held} == {"after_passes"}


def test_the_investigation_writes_nothing_and_copies_no_issue_text(
    flow: _Investigation, issue: dict[str, Any]
) -> None:
    assert set(issue["calls"]) == {"get_run"}
    assert {path: _digests(path) for path in issue["recorded"]} == issue["recorded"]
    produced = [path for path in flow.out.rglob("*") if path.is_file()]
    assert produced
    held = b"".join(path.read_bytes() for path in produced)
    held += "".join(found.get("printed", "") for found in issue["traces"].values()).encode()
    held += "".join(link.model_dump_json() for link in flow.links.values()).encode()
    assert [text for text in ISSUE_TEXT if text.encode() in held] == []


def test_a_healthy_run_retagged_to_the_bad_capsule_is_a_link_conflict(
    flow: _Investigation, issue: dict[str, Any]
) -> None:
    from novafabric.interop.mlflow_link import TAG_CAPSULE_RUN_ID

    tags = flow.client.runs[flow.runs[HEALTHY]].data.tags
    own = tags[TAG_CAPSULE_RUN_ID]
    replays = sorted(flow.out.glob("*/*/*"))
    tags[TAG_CAPSULE_RUN_ID] = flow.capsules[BAD].name  # someone with write access
    try:
        flow.client.calls.clear()
        assert flow.investigate(HEALTHY) == {"result": CONFLICT}
    finally:
        tags[TAG_CAPSULE_RUN_ID] = own
    assert set(flow.client.calls) == {"get_run"}
    assert sorted(flow.out.glob("*/*/*")) == replays, "something was replayed"
