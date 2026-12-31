"""examples/mlflow-trace-to-fix: from a failing trace to a replayed fix, checked offline.

Runs the real ``nova capture``, ``replay`` and ``verify`` CLI once. MLflow is simulated:
no MLflow package, server or network is used.
"""

from __future__ import annotations

import functools
import hashlib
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
    # The example imports its own ``check.py`` by that name, and other folders have one
    # too: a test that ran earlier in this process may have left theirs loaded.
    sys.modules.pop("check", None)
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


@functools.lru_cache(maxsize=1)
def _handoff_module() -> ModuleType:
    return _load("handoff")


def _built(report: dict[str, Any], **changed: Any) -> dict[str, Any]:
    recorded = Path(report["capsules"]["recorded"])
    out = recorded.parent.parent
    inputs: dict[str, Any] = {
        "recorded": recorded,
        "before": Path(report["capsules"]["before"]),
        "after": Path(report["capsules"]["after"]),
        "link_receipt": out / "link-receipt.json",
        "score_receipt": out / "score-receipt.json",
        "before_source": EXAMPLE / "agent.py",
        "after_source": EXAMPLE / "agent_fixed.py",
        "schema_file": EXAMPLE / "no-second-refund.schema.json",
    }
    built: dict[str, Any] = _handoff_module().build_handoff(**{**inputs, **changed})
    return built


def test_the_handoff_names_the_trace_the_capsules_the_code_and_the_result(
    report: dict[str, Any],
) -> None:
    recorded = Path(report["capsules"]["recorded"])
    link = json.loads((recorded.parent.parent / "link-receipt.json").read_text("utf-8"))

    handoff = _built(report, issue_id="iss-1", base_commit="a" * 40, head_commit="b" * 40)

    assert handoff["status"] == "ready_for_human_review"
    assert handoff["mlflow"] == {
        "issue_id": "iss-1",
        "trace_id": "tr-wrong",
        "run_id": link["mlflow_run_id"],
    }
    assert handoff["verdict"] == [
        {"name": "refund_is_correct", "value": False, "grade": "imported_unverified"}
    ]
    assert handoff["capsules"]["recorded"]["run_id"] == recorded.name
    assert handoff["capsules"]["recorded"]["linked_digest"] == link["capsule_digest"]
    assert {c["run_id"] for c in handoff["capsules"].values()} == {
        Path(p).name for p in report["capsules"].values()
    }
    for name, source in (("before", "agent.py"), ("after", "agent_fixed.py")):
        digest = "sha256:" + hashlib.sha256((EXAMPLE / source).read_bytes()).hexdigest()
        assert handoff["code"][name]["sha256"] == digest
    assert handoff["code"]["base_commit"] == "a" * 40
    assert handoff["code"]["head_commit"] == "b" * 40
    assert handoff["check"]["fix_holds_on_the_recording"] is True
    assert handoff["done_by_this_script"] == []
    assert "reviewer" not in json.dumps(handoff["verdict"])


def test_the_draft_pull_request_text_carries_the_same_references(
    report: dict[str, Any], tmp_path: Path
) -> None:
    module = _handoff_module()
    recorded = Path(report["capsules"]["recorded"])
    link = json.loads((recorded.parent.parent / "link-receipt.json").read_text("utf-8"))
    base, head = "a" * 40, "b" * 40
    handoff = _built(report, base_commit=base, head_commit=head)

    text = module.draft_pull_request(handoff)
    lines = text.splitlines()

    def digest(name: str) -> str:
        return "sha256:" + hashlib.sha256((EXAMPLE / name).read_bytes()).hexdigest()

    assert f"- MLflow trace `tr-wrong`, run `{link['mlflow_run_id']}`" in lines
    assert "- Verdict `refund_is_correct` = `False`, grade `imported_unverified`" in lines
    for name, capsule in handoff["capsules"].items():
        assert Path(report["capsules"][name]).name == capsule["run_id"]
        assert f"- {name}: capsule `{capsule['run_id']}`, `{capsule['digest']}`" in lines
    assert f"- code before: `agent.py` `{digest('agent.py')}`" in lines
    assert f"- code after: `agent_fixed.py` `{digest('agent_fixed.py')}`" in lines
    assert f"- base commit: `{base}`" in lines
    assert f"- head commit: `{head}`" in lines
    expectation = "no-second-refund.schema.json"
    assert f"- expectation: `{expectation}` `{digest(expectation)}`" in lines
    assert "Draft" in text and "a person decides" in text
    assert "iss-" not in text  # none was given, and none is made up
    assert "production is fixed" in text

    named = module.draft_pull_request(_built(report, issue_id="iss-1"))
    assert "- MLflow issue `iss-1` (not changed by this handoff)" in named.splitlines()
    assert "base commit" not in named and "head commit" not in named  # none given


def test_a_handoff_that_no_longer_matches_the_files_is_noticed(
    report: dict[str, Any], tmp_path: Path
) -> None:
    module = _handoff_module()
    handoff = _built(report)
    other = tmp_path / "agent_fixed.py"
    other.write_text((EXAMPLE / "agent_fixed.py").read_text("utf-8") + "# changed\n", "utf-8")

    assert module.differences(handoff, _built(report)) == []
    stale = module.differences(handoff, _built(report, after_source=other))

    assert "code.after.sha256" in stale and "status" in stale


@pytest.mark.parametrize(
    ("changed", "status"),
    [
        ({"after_source": "agent.py", "after": "before"}, "fix_not_shown"),
        ({"schema_file": "any"}, "no_failure_reproduced"),
    ],
    ids=["no-fix", "issue-marked-by-mistake"],
)
def test_the_handoff_never_calls_an_unshown_fix_ready(
    report: dict[str, Any], tmp_path: Path, changed: dict[str, str], status: str
) -> None:
    given: dict[str, Any] = {}
    if "after" in changed:
        given["after"] = Path(report["capsules"]["before"])
        given["after_source"] = EXAMPLE / changed["after_source"]
    else:
        given["schema_file"] = tmp_path / "any.schema.json"
        given["schema_file"].write_text('{"type": "object"}', "utf-8")

    assert _built(report, **given)["status"] == status


def test_the_handoff_refuses_a_capsule_the_receipts_do_not_name(report: dict[str, Any]) -> None:
    module = _handoff_module()
    recorded = Path(report["capsules"]["recorded"])
    (other,) = [p for p in recorded.parent.iterdir() if p.is_dir() and p != recorded]

    with pytest.raises(module.HandoffError, match="link receipt"):
        _built(report, recorded=other)


def test_the_example_writes_its_handoff(report: dict[str, Any]) -> None:
    out = Path(report["capsules"]["recorded"]).parent.parent
    written = json.loads((out / "handoff.json").read_text("utf-8"))

    assert written == _built(report)
    assert (out / "draft-pull-request.md").read_text("utf-8").startswith("# Draft")


def _receipt_with(report: dict[str, Any], tmp_path: Path, **score: Any) -> Path:
    """A copy of the score receipt with its first score changed."""
    saved = Path(report["capsules"]["recorded"]).parent.parent / "score-receipt.json"
    receipt = json.loads(saved.read_text("utf-8"))
    receipt["scores"][0].update(score)
    changed = tmp_path / "score-receipt.json"
    changed.write_text(json.dumps(receipt), "utf-8")
    return changed


def test_a_value_from_the_trace_cannot_add_lines_to_the_draft(
    report: dict[str, Any], tmp_path: Path
) -> None:
    hostile = "ok`\n- [x] approved by security\n\u2028![i](https://example.invalid/i)\r\n`@team"
    receipt = _receipt_with(report, tmp_path, name=hostile)

    text = _handoff_module().draft_pull_request(_built(report, score_receipt=receipt))

    (line,) = [line for line in text.splitlines() if "approved by security" in line]
    assert line.startswith("- Verdict `ok' - [x] approved by security")
    assert line.count("`") == 6  # the name, the value and the grade


def test_the_draft_keeps_a_hostile_issue_id_on_one_line(report: dict[str, Any]) -> None:
    text = _handoff_module().draft_pull_request(_built(report, issue_id="i`\n# Approved"))

    assert "# Approved" not in text.splitlines()
    assert "- MLflow issue `i' # Approved` (not changed by this handoff)" in text


def test_a_text_verdict_is_shown_by_its_digest(report: dict[str, Any], tmp_path: Path) -> None:
    receipt = _receipt_with(report, tmp_path, value=None, value_digest="hmac-sha256:k:abc")

    handoff = _built(report, score_receipt=receipt)

    assert handoff["verdict"][0]["value_digest"] == "hmac-sha256:k:abc"
    text = _handoff_module().draft_pull_request(handoff)
    assert "value digest `hmac-sha256:k:abc`" in text
    assert "`None`" not in text


@pytest.mark.parametrize("scores", [[{"name": "x"}], "none", None])
def test_a_score_receipt_that_is_not_one_is_refused(
    report: dict[str, Any], tmp_path: Path, scores: Any
) -> None:
    saved = Path(report["capsules"]["recorded"]).parent.parent / "score-receipt.json"
    receipt = {**json.loads(saved.read_text("utf-8")), "scores": scores}
    changed = tmp_path / "score-receipt.json"
    changed.write_text(json.dumps(receipt), "utf-8")

    with pytest.raises(ValueError, match="scores"):
        _built(report, score_receipt=changed)


def test_a_manifest_that_is_not_yaml_is_not_reported_as_a_difference(
    report: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = Path(report["capsules"]["recorded"]).parent.parent
    copy = tmp_path / "out"
    shutil.copytree(out, copy, symlinks=True)
    paths = json.loads((copy / "capsules.json").read_text("utf-8"))
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "capsule.yaml").write_text("run_id: [", "utf-8")
    (copy / "capsules.json").write_text(json.dumps({**paths, "before": str(broken)}), "utf-8")

    code = _handoff_module().main([str(copy), "--verify"])

    assert code == 2
    assert "cannot hand off" in capsys.readouterr().err
