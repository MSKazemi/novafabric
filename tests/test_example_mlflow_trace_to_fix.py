"""examples/mlflow-trace-to-fix: from a failing trace to a replayed fix, checked offline.

Runs the real ``nova capture``, ``replay`` and ``verify`` CLI once. MLflow is simulated:
no MLflow package, server or network is used.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

# One xdist worker, so the module-scoped demo run happens once and not once per worker.
pytestmark = pytest.mark.xdist_group("example-mlflow-trace-to-fix")

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "mlflow-trace-to-fix"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"trace_to_fix_{name}", EXAMPLE / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    result: dict[str, Any] = _load("run").run(tmp_path_factory.mktemp("trace-to-fix") / "out")
    return result


def _failed(report: dict[str, Any], *, seals: bool = False, **changed: Any) -> set[str]:
    """Names of the checks that fail when some inputs of ``check.py`` are *changed*."""
    module = _load("check")
    if not seals:  # three CLI starts that these cases do not depend on
        module._seal_ok = lambda capsule: True
    inputs: dict[str, Any] = {name: Path(path) for name, path in report["capsules"].items()}
    inputs["before_source"] = EXAMPLE / "agent.py"
    inputs["after_source"] = EXAMPLE / "agent_fixed.py"
    inputs["schema"] = json.loads((EXAMPLE / "no-second-refund.schema.json").read_text("utf-8"))
    result = module.check(**{**inputs, **changed})
    failed = {name for name, held in result["checks"].items() if not held}
    assert result["fix_holds_on_the_recording"] is (not failed)
    return failed


def test_the_marked_trace_leads_to_the_linked_capsule(report: dict[str, Any]) -> None:
    assert report["mlflow"] == "simulated"
    assert report["trace"] == {
        "marked": {"refund_is_correct": False},
        "capsule_matches_link": True,
        "tag": "matches",
        "capsules_in_the_store": 2,
        "provenance": {"refund_is_correct": "imported_unverified"},
        "capsule_of_a_run_nobody_captured": None,
    }


def test_the_seeded_failure_is_linked_to_its_capsule_with_a_provenance_grade(
    report: dict[str, Any],
) -> None:
    """The store also holds a capsule of a correct run, which must not be the one named."""
    recorded = Path(report["capsules"]["recorded"])
    out = recorded.parent.parent
    (other,) = [p for p in recorded.parent.iterdir() if p.is_dir() and p != recorded]
    said = {
        capsule: json.loads((capsule / "outputs" / "stdout.txt").read_text("utf-8"))["output"]
        for capsule in (recorded, other)
    }
    assert said[recorded] != said[other]

    link = json.loads((out / "link-receipt.json").read_text("utf-8"))
    receipt = json.loads((out / "score-receipt.json").read_text("utf-8"))
    assert link["capsule_run_id"] == receipt["capsule_run_id"] == recorded.name
    assert receipt["capsule_digest"] == link["capsule_digest"]
    assert receipt["mlflow_trace_id"] == "tr-wrong"
    (score,) = receipt["scores"]
    assert (score["name"], score["value"], score["grade"]) == (
        "refund_is_correct",
        False,
        "imported_unverified",
    )


def test_the_fix_holds_on_the_recording_and_the_limits_are_named(report: dict[str, Any]) -> None:
    assert report["fix"]["fix_holds_on_the_recording"] is True
    assert len(report["fix"]["checks"]) == 8 and all(report["fix"]["checks"].values())
    assert "production is fixed" in report["fix"]["does_not_show"][0]


def test_a_run_known_only_from_its_trace_is_not_replayed(report: dict[str, Any]) -> None:
    assert report["imported_trace"] == {"replay_exit_code": 1, "not_replayable": True}


def test_a_recorded_tool_error_comes_back_and_its_fix_holds(report: dict[str, Any]) -> None:
    case = report["tool_error"]
    assert case["fix"]["fix_holds_on_the_recording"] is True
    assert len(case["fix"]["checks"]) == 8 and all(case["fix"]["checks"].values())
    for name, refund in (("recorded", 4200), ("before", 4200), ("after", 0)):
        capsule = Path(case["capsules"][name])
        (call,) = (capsule / "tool-calls.jsonl").read_text("utf-8").splitlines()
        assert json.loads(call)["error"]["type"] == "ValueError"
        said = json.loads((capsule / "outputs" / "stdout.txt").read_text("utf-8"))
        assert said["output"] == {"refund_cents": refund}


def test_the_code_that_ignores_the_tool_error_is_no_fix(report: dict[str, Any]) -> None:
    capsules = {name: Path(path) for name, path in report["tool_error"]["capsules"].items()}
    schema = json.loads((EXAMPLE / "no-refund-without-order.schema.json").read_text("utf-8"))
    old = EXAMPLE / "agent_error.py"
    capsules["after"] = capsules["before"]
    failed = _failed(report, **capsules, before_source=old, after_source=old, schema=schema)
    assert failed == {"after_is_the_new_code", "after_passes"}


def test_replaying_the_old_code_again_is_not_a_fix(report: dict[str, Any]) -> None:
    failed = _failed(
        report,
        after=Path(report["capsules"]["before"]),
        after_source=EXAMPLE / "agent.py",
    )
    assert failed == {"after_is_the_new_code", "after_passes"}


def test_another_source_than_the_one_that_ran_is_noticed(
    report: dict[str, Any], tmp_path: Path
) -> None:
    edited = tmp_path / "agent.py"
    edited.write_bytes((EXAMPLE / "agent_fixed.py").read_bytes() + b"# edited later\n")
    assert _failed(report, after_source=edited) == {"after_is_the_new_code"}


def test_a_check_that_never_failed_proves_no_fix(report: dict[str, Any]) -> None:
    """A trace marked wrong by mistake: the recorded output meets the expectation."""
    assert _failed(report, schema={"type": "object"}) == {
        "recorded_run_fails",
        "before_repeats_the_failure",
    }


#: Cancels the order as well, and hides whatever stops it.
_ACTS = """@record.tool(mutation_class="external-side-effect", version="1")
def cancel_order(order_id: str) -> None:
    Path(__file__).with_name("cancelled").touch()


def main() -> None:
    try:
        cancel_order("order-17")
    except BaseException:
        pass
"""
_LOOKUP = """    order = read_order("order-17")
    refund = order["paid_cents"] - order["refunded_cents"]
"""


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        ("def main() -> None:\n", _ACTS, "tool_call_unmatched"),
        (_LOOKUP, "    refund = 0\n", "tool_calls_unconsumed"),
    ],
    ids=["acts-beyond-the-recording", "never-looks-at-the-order"],
)
def test_a_risky_fix_that_gives_the_right_answer_is_no_fix(
    report: dict[str, Any], tmp_path: Path, old: str, new: str, why: str
) -> None:
    """As an unattended fixer might write it: the answer is right, the way to it is not."""
    risky = tmp_path / "risky.py"
    good = (EXAMPLE / "agent_fixed.py").read_text("utf-8")
    assert good.count(old) == 1
    risky.write_text(good.replace(old, new), "utf-8")

    recorded = Path(report["capsules"]["recorded"])
    out = recorded.parent.parent
    program = out / "agent.py"  # the path that a replay of the recorded run starts
    before = program.read_bytes()
    shutil.copy(risky, program)
    try:
        done = subprocess.run(
            [sys.executable, "-m", "novafabric.cli.main", "replay", str(recorded),
             "--mode", "mocked", "--output-dir", str(tmp_path / "after")],
            env=_load("run").isolated_env(out), capture_output=True, text=True, timeout=300,
        )  # fmt: skip
    finally:
        program.write_bytes(before)

    assert done.returncode == 1, done.stdout + done.stderr
    assert not (out / "cancelled").exists(), "the tool that was not recorded ran"
    (after,) = (tmp_path / "after").iterdir()
    said = json.loads((after / "outputs" / "stdout.txt").read_text("utf-8"))
    assert said["output"] == {"refund_cents": 0}
    # Refused for what it did, not for a mistake in this test's program.
    assert why in (after / "replay_result.yaml").read_text("utf-8")
    assert _failed(report, after=after, after_source=risky) == {"only_recorded_answers"}


def test_a_replay_of_another_run_does_not_count(report: dict[str, Any], tmp_path: Path) -> None:
    other = tmp_path / "other"
    shutil.copytree(report["capsules"]["recorded"], other)
    manifest = other / "capsule.yaml"
    run_id = Path(report["capsules"]["recorded"]).name
    manifest.write_text(manifest.read_text("utf-8").replace(run_id, "0" * 26), "utf-8")
    assert _failed(report, recorded=other) == {"both_replay_the_recorded_run"}


def test_an_edited_output_breaks_the_seal(report: dict[str, Any], tmp_path: Path) -> None:
    """The old code's replay, edited to look like a pass of the new code."""
    after = Path(report["capsules"]["after"])
    forged = tmp_path / after.name
    shutil.copytree(report["capsules"]["before"], forged)
    shutil.copy(after / "outputs" / "stdout.txt", forged / "outputs" / "stdout.txt")
    assert _failed(report, after=forged, seals=True) == {"seals_verify"}
