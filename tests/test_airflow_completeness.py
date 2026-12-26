"""DAG run completeness gate of integrations/airflow. Airflow is not imported."""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

SRC = Path(__file__).resolve().parent.parent / "integrations" / "airflow" / "src"
sys.path.insert(0, str(SRC))

from novafabric_airflow import completeness, evidence, receipts  # noqa: E402

RUN = {"dag_id": "d", "dag_run_id": "r"}
EXPECTED = frozenset({("plan", -1), ("work", 0), ("work", 1)})


def _nova(tmp_path: Path) -> str:
    """A stand-in: rejects a capsule holding ``invalid``, or ``badsig`` on verify."""
    script = tmp_path / "nova"
    script.write_text(
        '#!/bin/sh\nfor a; do last=$a; done\n[ -e "$last/invalid" ] && exit 1\n'
        '[ "$1" = verify ] && [ -e "$last/badsig" ] && exit 1\nexit 0\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return str(script)


class _Run:
    """A finished DAG run: ``plan`` took two tries, ``work`` is mapped twice."""

    def __init__(self, tmp_path: Path) -> None:
        self.capsules = tmp_path / "capsules"
        self.store = tmp_path / "receipts"
        self.capsules.mkdir()
        self.store.mkdir()
        self.nova = _nova(tmp_path)
        self.states = [
            completeness.TaskState("plan", -1, 2, "success"),
            completeness.TaskState("work", 0, 1, "success"),
            completeness.TaskState("work", 1, 1, "failed"),
        ]
        for task, index, number in (("plan", -1, 1), ("plan", -1, 2),
                                    ("work", 0, 1), ("work", 1, 1)):
            self.add(task, index, number)

    def capsule(self, task: str, index: int, number: int, body: str = "") -> Path:
        """``<root>/<attempt>/<unique>/<capsule>``, the layout ``capture`` writes."""
        name = f"{task}_{index}_{number}".replace("-", "m")
        if body:
            name = f"{name}_{body}"
        attempt = evidence.Attempt("d", "r", task, index, number)
        return self.capsules / attempt.directory_name() / name / name

    def add(self, task: str, index: int, number: int, body: str = "") -> Path:
        capsule = self.capsule(task, index, number, body)
        capsule.mkdir(parents=True)
        (capsule / "capsule.yaml").write_text(
            f"run_id: {capsule.name}\ncreated_at: '2027-01-04T00:0{number}:00.000000Z'\n",
            encoding="utf-8")
        attempt = evidence.Attempt("d", "r", task, index, number)
        assert receipts.record(attempt, str(capsule), str(self.capsules), str(self.store))
        return capsule

    def evaluate(
        self, states: object = "same", *, limit: int | None = None, **policy: object
    ) -> completeness.Report:
        return completeness.evaluate(
            completeness.Policy(expected=EXPECTED, **policy),  # type: ignore[arg-type]
            self.states if states == "same" else states,  # type: ignore[arg-type]
            str(self.capsules),
            str(self.store),
            nova=self.nova,
            **RUN,
            **({} if limit is None else {"max_capsules": limit}),  # type: ignore[arg-type]
        )


def _reasons(report: completeness.Report) -> set[tuple[str | None, int | None, str]]:
    return {(f.task_id, f.map_index, f.reason) for f in report.findings}


def test_complete_run_with_a_retry_and_mapped_tasks_passes(tmp_path: Path) -> None:
    report = _Run(tmp_path).evaluate()
    assert (report.verdict, report.findings) == (completeness.PASS, ())
    assert [(r.task_id, r.map_index, r.try_number) for r in report.evidence] == [
        ("plan", -1, 1), ("plan", -1, 2), ("work", 0, 1), ("work", 1, 1)]
    assert report.seal_checked and not report.signer_pinned
    assert str(tmp_path) not in str(report.to_dict())
    completeness.require_pass(report)


def test_a_withheld_earlier_try_fails_and_the_gate_raises(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    attempt = evidence.Attempt("d", "r", "plan", -1, 1)
    shutil.rmtree(run.store / attempt.directory_name())
    report = run.evaluate()
    assert report.verdict == completeness.FAIL
    assert _reasons(report) == {("plan", -1, "missing_capsule")}
    with pytest.raises(completeness.EvidenceIncompleteError, match="missing_capsule"):
        completeness.require_pass(report)


@pytest.mark.parametrize(
    ("damage", "reason"),
    [("delete", "capsule_unavailable"), ("unreadable", "capsule_unavailable"),
     ("edit", "capsule_changed")],
)
def test_a_missing_unreadable_or_changed_capsule_fails(
    tmp_path: Path, damage: str, reason: str
) -> None:
    if damage == "unreadable" and os.geteuid() == 0:
        pytest.skip("root reads any file")
    run = _Run(tmp_path)
    capsule = run.capsule("work", 0, 1)
    if damage == "delete":
        shutil.rmtree(capsule)
    elif damage == "edit":
        (capsule / "capsule.yaml").write_text("edited", encoding="utf-8")
    else:
        (capsule / "capsule.yaml").chmod(0)
    try:
        report = run.evaluate()
    finally:
        if damage == "unreadable":
            (capsule / "capsule.yaml").chmod(0o600)
    assert report.verdict == completeness.FAIL
    assert _reasons(report) == {("work", 0, reason)}


@pytest.mark.parametrize("marker", ["invalid", "badsig"])
def test_a_rejected_capsule_or_signature_fails(tmp_path: Path, marker: str) -> None:
    run = _Run(tmp_path)
    attempt = evidence.Attempt("d", "r", "work", 0, 1)
    shutil.rmtree(run.store / attempt.directory_name())
    shutil.rmtree(run.capsule("work", 0, 1))
    capsule = run.capsule("work", 0, 1)
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("x", encoding="utf-8")
    (capsule / marker).write_text("", encoding="utf-8")
    assert receipts.record(attempt, str(capsule), str(run.capsules), str(run.store))
    assert _reasons(run.evaluate()) == {("work", 0, "capsule_invalid")}
    if marker == "badsig":
        assert run.evaluate(require_seal=False).verdict == completeness.PASS


def test_a_capsule_made_for_another_run_does_not_count(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    attempt = evidence.Attempt("d", "r", "work", 0, 1)
    shutil.rmtree(run.store / attempt.directory_name())
    other = evidence.Attempt("d", "earlier", "work", 0, 1)
    borrowed = run.capsules / other.directory_name() / "u" / "borrowed"
    borrowed.mkdir(parents=True)
    (borrowed / "capsule.yaml").write_text("borrowed", encoding="utf-8")
    assert receipts.record(attempt, str(borrowed), str(run.capsules), str(run.store))
    assert _reasons(run.evaluate()) == {("work", 0, "capsule_invalid")}


def test_the_report_names_what_the_policy_left_out(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    assert (run.evaluate().may_skip, run.evaluate().not_captured) == ((), ())
    for states in ("same", None):  # also in a report that is not a PASS
        report = run.evaluate(
            states, may_skip=frozenset({"work", "plan"}), not_captured=frozenset({"gate"}))
        shown = json.loads(json.dumps(report.to_dict()))
        assert (shown["may_skip"], shown["not_captured"]) == (["plan", "work"], ["gate"])


def _lose(run: _Run, *numbers: int) -> None:
    for number in numbers:
        attempt = evidence.Attempt("d", "r", "plan", -1, number)
        shutil.rmtree(run.store / attempt.directory_name())
        shutil.rmtree(run.capsule("plan", -1, number))


@pytest.mark.parametrize("without", [1, 2])
def test_a_try_that_may_have_reattached_is_unknown_not_missing(
    tmp_path: Path, without: int
) -> None:
    """One job outlived a try, so one capsule covers both; the receipt names one of them."""
    run = _Run(tmp_path)
    _lose(run, without)
    report = run.evaluate(may_reattach=frozenset({"plan"}))
    assert report.verdict == completeness.UNKNOWN
    assert report.findings == (
        completeness.Finding("may_have_reattached", "plan", -1, without),)
    assert report.to_dict()["may_reattach"] == ("plan",)
    with pytest.raises(completeness.EvidenceIncompleteError, match="may_have_reattached"):
        completeness.require_pass(report)
    # Nobody said so: the same evidence is a lost capsule.
    assert _reasons(run.evaluate()) == {("plan", -1, "missing_capsule")}


def test_reattaching_excuses_nothing_without_a_good_capsule_of_the_same_task(
    tmp_path: Path,
) -> None:
    policy = {"may_reattach": frozenset({"plan"})}
    run = _Run(tmp_path)
    assert run.evaluate(**policy).verdict == completeness.PASS  # each try has its own
    shutil.rmtree(run.capsule("work", 0, 1))
    shutil.rmtree(run.store / evidence.Attempt("d", "r", "work", 0, 1).directory_name())
    _lose(run, 2)
    (run.capsule("plan", -1, 1) / "capsule.yaml").write_text("edited", encoding="utf-8")
    report = run.evaluate(**policy)
    assert report.verdict == completeness.FAIL
    assert _reasons(report) == {
        ("plan", -1, "capsule_changed"), ("plan", -1, "missing_capsule"),
        ("work", 0, "missing_capsule"),
    }
    _lose(run, 1)
    assert ("plan", -1, "missing_capsule") in _reasons(run.evaluate(**policy))


def _exchange_tries(run: _Run) -> None:
    """By somebody who knows the layout: each capsule moves to the other try's directory,
    unchanged, and gets a receipt that fits."""
    one, two = run.capsule("plan", -1, 1), run.capsule("plan", -1, 2)
    first, second = (evidence.Attempt("d", "r", "plan", -1, n) for n in (1, 2))
    for attempt in (first, second):
        shutil.rmtree(run.store / attempt.directory_name())
    for source, target, attempt in ((one, two, second), (two, one, first)):
        moved = target.parent / source.name
        source.rename(moved)
        assert receipts.record(attempt, str(moved), str(run.capsules), str(run.store))


def test_exchanged_tries_are_not_a_pass(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    _exchange_tries(run)
    report = run.evaluate()
    # Not FAIL: a wrong clock on one worker looks the same.
    assert report.verdict == completeness.UNKNOWN
    assert report.findings == (completeness.Finding("tries_out_of_order", "plan", -1),)


@pytest.mark.parametrize("limit", [1, 3, 4])
def test_the_number_of_nova_runs_has_a_limit(tmp_path: Path, limit: int) -> None:
    run = _Run(tmp_path)  # four capsules, two nova runs for each
    calls = tmp_path / "calls"
    Path(run.nova).write_text(f'#!/bin/sh\necho "$1" >> "{calls}"\n', encoding="utf-8")
    report = run.evaluate(limit=limit)
    assert calls.read_text(encoding="utf-8").split() == ["validate", "verify"] * limit
    assert len(report.evidence) == limit
    if limit == 4:
        assert (report.verdict, report.findings) == (completeness.PASS, ())
        return
    assert report.verdict == completeness.UNKNOWN
    assert report.findings == (completeness.Finding(
        "capsule_limit_reached",
        detail=f"{4 - limit} capsules not checked, max_capsules is {limit}"),)
    with pytest.raises(completeness.EvidenceIncompleteError, match="capsules not checked"):
        completeness.require_pass(report)


def test_a_missing_capsule_is_found_beyond_the_limit(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    run.add("work", 1, 2)
    run.states[2] = replace(run.states[2], try_number=2)
    shutil.rmtree(run.store / evidence.Attempt("d", "r", "work", 1, 1).directory_name())
    # The limit is used up by both tries of plan and by work 0.
    report = run.evaluate(limit=3)
    assert report.verdict == completeness.FAIL
    assert _reasons(report) == {
        ("work", 1, "missing_capsule"), (None, None, "capsule_limit_reached")}
    # The try that was not checked may have a good capsule, which would cover both.
    report = run.evaluate(limit=3, may_reattach=frozenset({"work"}))
    assert report.verdict == completeness.UNKNOWN
    assert _reasons(report) == {
        ("work", 1, "may_have_reattached"), (None, None, "capsule_limit_reached")}


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_that_checks_nothing_is_refused(tmp_path: Path, limit: int) -> None:
    with pytest.raises(ValueError, match="max_capsules"):
        _Run(tmp_path).evaluate(limit=limit)


def test_unexpected_children_and_tries_fail(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    run.add("work", 2, 1)
    run.add("plan", -1, 3)
    run.states.append(completeness.TaskState("extra", -1, 1, "success"))
    assert _reasons(run.evaluate()) == {
        ("work", 2, "unexpected_instance"),
        ("extra", -1, "unexpected_instance"),
        ("plan", -1, "unexpected_try"),
    }


def test_limit_a_deleted_receipt_of_an_unreported_child_is_not_detected(tmp_path: Path) -> None:
    """A documented limit, not a wish: nothing is left that names the child."""
    run = _Run(tmp_path)
    run.add("work", 2, 1)
    child = evidence.Attempt("d", "r", "work", 2, 1).directory_name()
    assert _reasons(run.evaluate()) == {("work", 2, "unexpected_instance")}
    shutil.rmtree(run.store / child)
    assert run.evaluate().verdict == completeness.PASS  # though its capsule is still there
    assert (run.capsules / child).is_dir()
    # The scheduler's own list still shows it.
    reported = [*run.states, completeness.TaskState("work", 2, 1, "success")]
    assert _reasons(run.evaluate(reported)) == {("work", 2, "unexpected_instance")}


def test_two_capsules_for_one_try_or_one_for_two_tries_fail(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    run.add("work", 0, 1, body="second")
    assert _reasons(run.evaluate()) == {("work", 0, "conflicting_capsules")}

    (tmp_path / "other").mkdir()
    other = _Run(tmp_path / "other")
    attempt = evidence.Attempt("d", "r", "work", 1, 1)
    shutil.rmtree(other.store / attempt.directory_name())
    assert receipts.record(
        attempt, str(other.capsule("work", 0, 1)), str(other.capsules), str(other.store))
    assert _reasons(other.evaluate()) == {
        ("work", 0, "shared_capsule"), ("work", 1, "shared_capsule")}


@pytest.mark.parametrize(
    ("state", "number", "verdict", "reason"),
    [
        ("removed", 1, "FAIL", "removed"),
        ("upstream_failed", 0, "FAIL", "never_ran"),
        ("success", 0, "FAIL", "no_attempt"),
        ("skipped", 0, "FAIL", "skipped_not_allowed"),
        ("running", 1, "UNKNOWN", "not_finished"),
        (None, 0, "UNKNOWN", "not_finished"),
        ("success", 10**9, "UNKNOWN", "try_number_out_of_range"),
    ],
)
def test_task_states_that_are_not_a_pass(
    tmp_path: Path, state: str | None, number: int, verdict: str, reason: str
) -> None:
    run = _Run(tmp_path)
    attempt = evidence.Attempt("d", "r", "work", 1, 1)
    shutil.rmtree(run.store / attempt.directory_name())
    run.states[2] = replace(run.states[2], state=state, try_number=number)
    report = run.evaluate()
    assert report.verdict == verdict
    assert _reasons(report) == {("work", 1, reason)}


def test_an_allowed_skip_needs_no_capsule(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    attempt = evidence.Attempt("d", "r", "work", 1, 1)
    shutil.rmtree(run.store / attempt.directory_name())
    run.states[2] = completeness.TaskState("work", 1, 0, "skipped")
    assert run.evaluate(may_skip=frozenset({"work"})).verdict == completeness.PASS


def test_an_allowed_skip_does_not_excuse_the_earlier_tries(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    run.states[2] = completeness.TaskState("work", 1, 3, "skipped")
    report = run.evaluate(may_skip=frozenset({"work"}))

    assert report.verdict == completeness.FAIL
    assert _reasons(report) == {("work", 1, "missing_capsule")}


def test_a_task_the_scheduler_did_not_report_or_reported_twice_fails(
    tmp_path: Path,
) -> None:
    run = _Run(tmp_path)
    assert _reasons(run.evaluate(run.states[:2])) == {("work", 1, "not_reported")}
    assert _reasons(run.evaluate([*run.states, run.states[0]])) == {
        ("plan", -1, "reported_twice")}


def test_an_unavailable_source_is_unknown_not_pass(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    report = run.evaluate(None)
    assert (report.verdict, _reasons(report)) == (
        completeness.UNKNOWN, {(None, None, "scheduler_unavailable")})
    with pytest.raises(completeness.EvidenceIncompleteError):
        completeness.require_pass(report)

    run.nova = str(tmp_path / "no-nova")
    assert run.evaluate().verdict == completeness.UNKNOWN
    shutil.rmtree(run.store)
    assert _reasons(run.evaluate()) == {(None, None, "receipt_store_unavailable")}


def test_an_unreadable_receipt_is_unknown(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    directory = next(run.store.iterdir())
    (directory / "junk.json").write_text("{", encoding="utf-8")
    report = run.evaluate()
    assert (report.verdict, _reasons(report)) == (
        completeness.UNKNOWN, {(None, None, "unreadable_receipt")})
    (finding,) = report.findings
    assert finding.detail == (
        f"cannot read '{directory.name}/junk.json'; "
        "may belong to another DAG run, deployment or owner")
    with pytest.raises(completeness.EvidenceIncompleteError, match="junk.json"):
        completeness.require_pass(report)


def test_unreadable_receipts_of_another_deployment_are_named_and_bounded(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    assert run.evaluate().verdict == completeness.PASS
    other = run.store / "other-tenant"
    other.mkdir()
    for name in ("a\n", "b", "c", "d", "e"):
        (other / f"{name}.json").write_text("{", encoding="utf-8")
    report = run.evaluate()
    assert report.verdict == completeness.UNKNOWN
    (finding,) = report.findings
    assert finding.detail is not None and "\n" not in finding.detail
    assert "'other-tenant/c.json' and 2 more; may belong to another" in finding.detail
    assert "d.json" not in finding.detail


def test_only_an_unreadable_receipt_has_a_detail(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    report = run.evaluate(states=None)
    assert [(f.reason, f.detail) for f in report.findings] == [("scheduler_unavailable", None)]


def test_a_policy_cannot_be_emptied_or_override_an_expected_task() -> None:
    with pytest.raises(ValueError):
        completeness.Policy(expected=frozenset())
    with pytest.raises(ValueError):
        completeness.Policy(expected=EXPECTED, not_captured=frozenset({"work"}))
    with pytest.raises(ValueError):
        completeness.Policy(expected=EXPECTED, require_seal=False, ca_bundle="ca.pem")


def test_a_task_that_is_not_captured_is_ignored_only_without_a_capsule(
    tmp_path: Path,
) -> None:
    run = _Run(tmp_path)
    run.states.append(completeness.TaskState("gate", -1, 1, "running"))
    ignore = frozenset({"gate"})
    assert run.evaluate(not_captured=ignore).verdict == completeness.PASS
    run.add("gate", -1, 1)
    assert _reasons(run.evaluate(not_captured=ignore)) == {
        ("gate", -1, "unexpected_instance")}


def test_a_loop_that_ran_once_can_pass(tmp_path: Path) -> None:
    """One iteration left one capsule, and Airflow also reports the loop's own gate task."""
    run = _Run(tmp_path)
    run.states.append(completeness.TaskState("loop.__loop_gate", -1, 1, "success"))
    assert _reasons(run.evaluate()) == {("loop.__loop_gate", -1, "unexpected_instance")}
    ignore = frozenset({"loop.__loop_gate"})
    assert run.evaluate(not_captured=ignore).verdict == completeness.PASS


def test_loop_iterations_are_never_a_pass(tmp_path: Path) -> None:
    """A task loop's iterations share map index and try, so a receipt cannot tell them apart."""
    run = _Run(tmp_path)
    run.add("plan", -1, 1, "second-iteration")
    report = run.evaluate()
    assert report.verdict == completeness.FAIL
    assert ("plan", -1, "conflicting_capsules") in _reasons(report)

    twice = [*run.states, run.states[0]]
    assert ("plan", -1, "reported_twice") in _reasons(run.evaluate(twice))


def _page(run: _Run, start: int, stop: int, **changes: Any) -> dict[str, Any]:
    """An answer of Airflow's REST API, with the fields that are read."""
    return {
        "total_entries": len(run.states),
        "task_instances": [
            {"id": f"ti-{n}", "dag_id": "d", "dag_run_id": "r", "in_loop": False,
             **vars(run.states[n]), **changes}
            for n in range(start, stop)
        ],
    }


def test_task_states_come_from_the_rest_pages(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    states = completeness.task_states([_page(run, 0, 2), _page(run, 2, 3)], **RUN)
    assert states == tuple(run.states)
    assert run.evaluate(states).verdict == completeness.PASS


@pytest.mark.parametrize(
    ("state", "number", "reason"),
    [
        # Airflow has no "canceled": a person stops a task by marking it. While it runs:
        ("failed", 1, "missing_capsule"),
        ("success", 1, "missing_capsule"),
        ("skipped", 1, "skipped_not_allowed"),
        # Before it ran:
        ("failed", 0, "no_attempt"),
        ("success", 0, "no_attempt"),
    ],
)
def test_a_mapped_task_stopped_by_hand_is_not_a_pass_without_its_capsule(
    tmp_path: Path, state: str, number: int, reason: str
) -> None:
    run = _Run(tmp_path)
    shutil.rmtree(run.store / evidence.Attempt("d", "r", "work", 1, 1).directory_name())
    shutil.rmtree(run.capsule("work", 1, 1))
    run.states[2] = completeness.TaskState("work", 1, number, state)
    states = completeness.task_states([_page(run, 0, 3)], **RUN)
    report = run.evaluate(states)
    assert report.verdict == completeness.FAIL
    assert _reasons(report) == {("work", 1, reason)}
    with pytest.raises(completeness.EvidenceIncompleteError, match=reason):
        completeness.require_pass(report)


def test_a_mapped_task_stopped_by_hand_with_its_capsule_is_complete_evidence(
    tmp_path: Path,
) -> None:
    """``PASS`` is about evidence: ``work`` 1 is ``failed``, and its try left a capsule."""
    run = _Run(tmp_path)
    states = completeness.task_states([_page(run, 0, 3)], **RUN)
    assert run.evaluate(states).verdict == completeness.PASS


@pytest.mark.parametrize("number", [0, 1])  # skipped before it ran, or while it ran
def test_may_skip_passes_a_skipped_mapped_task_without_a_receipt(
    tmp_path: Path, number: int
) -> None:
    run = _Run(tmp_path)
    shutil.rmtree(run.store / evidence.Attempt("d", "r", "work", 1, 1).directory_name())
    shutil.rmtree(run.capsule("work", 1, 1))
    run.states[2] = completeness.TaskState("work", 1, number, "skipped")
    states = completeness.task_states([_page(run, 0, 3)], **RUN)
    report = run.evaluate(states, may_skip=frozenset({"work"}))
    assert (report.verdict, report.findings) == (completeness.PASS, ())


def test_a_skipped_mapped_task_needs_may_skip_even_with_its_capsule(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    run.states[2] = completeness.TaskState("work", 1, 1, "skipped")
    states = completeness.task_states([_page(run, 0, 3)], **RUN)
    assert _reasons(run.evaluate(states)) == {("work", 1, "skipped_not_allowed")}
    may_skip = frozenset({"work"})
    assert run.evaluate(states, may_skip=may_skip).verdict == completeness.PASS
    # A receipt that is there is still checked.
    shutil.rmtree(run.capsule("work", 1, 1))
    assert _reasons(run.evaluate(states, may_skip=may_skip)) == {
        ("work", 1, "capsule_unavailable")}


def test_an_incomplete_or_foreign_listing_is_unknown(tmp_path: Path) -> None:
    run = _Run(tmp_path)
    whole = _page(run, 0, 3)
    grown = {**_page(run, 2, 3), "total_entries": 4}
    for pages in (
        [], [_page(run, 0, 2)], [_page(run, 0, 2), _page(run, 1, 2)], [whole, whole],
        [_page(run, 0, 2), grown], [{**whole, "total_entries": None}],
        [_page(run, 0, 3, dag_id="x")], [_page(run, 0, 3, dag_run_id="x")],
        [_page(run, 0, 3, try_number="1")], [_page(run, 0, 3, state=1)],
        [{"detail": "Not authenticated"}],
    ):
        states = completeness.task_states(pages, **RUN)
        assert states is None, pages
    assert run.evaluate(None).verdict == completeness.UNKNOWN


def test_the_gate_counts_only_its_own_deployment(tmp_path: Path) -> None:
    run = _Run(tmp_path)

    def evaluate(deployment: str | None) -> completeness.Report:
        return completeness.evaluate(
            completeness.Policy(expected=frozenset({("plan", -1)})),
            [completeness.TaskState("plan", -1, 1, "success")],
            str(run.capsules), str(run.store), nova=run.nova, deployment=deployment, **RUN)

    shutil.rmtree(run.store)
    run.store.mkdir()

    def add(deployment: str | None) -> None:
        attempt = evidence.Attempt("d", "r", "plan", -1, 1, deployment)
        name = f"capsule-{deployment}"
        capsule = run.capsules / attempt.directory_name() / name / name
        capsule.mkdir(parents=True)
        (capsule / "capsule.yaml").write_text(name, encoding="utf-8")
        assert receipts.record(attempt, str(capsule), str(run.capsules), str(run.store))

    add("a")
    add("b")
    for name in ("a", "b"):
        report = evaluate(name)
        assert report.verdict == completeness.PASS
        assert [r.capsule_run_id for r in report.evidence] == [f"capsule-{name}"]
        assert report.to_dict()["deployment"] == name
    assert _reasons(evaluate("c")) == {("plan", -1, "missing_capsule")}
    unnamed = evaluate(None)
    assert unnamed.verdict == completeness.UNKNOWN
    assert _reasons(unnamed) == {("plan", -1, "deployment_unknown")}

    add(None)  # may be a second capsule of either
    for asked in ("a", None, "c"):
        assert evaluate(asked).verdict == completeness.UNKNOWN


REGION = "0198c0de-0000-7000-8000-000000000001"
RERUN = "0198c0de-0000-7000-8000-000000000002"
EXPANSION = "0198c0de-0000-7000-8000-000000000003"


class _LoopRun(_Run):
    """``plan`` ran three loop iterations; the second needed two tries."""

    def __init__(self, tmp_path: Path) -> None:
        self.minute = 0
        super().__init__(tmp_path)
        shutil.rmtree(self.store)
        self.store.mkdir()
        self.states = []
        for iteration, tries in ((1, 1), (2, 2), (3, 1)):
            for number in range(1, tries + 1):
                self.add_loop(iteration, number)
            self.states.append(
                completeness.TaskState("plan", -1, tries, "success", iteration, REGION))

    def add_loop(
        self, iteration: int | None, number: int, trajectory: int = 1, index: int = -1
    ) -> evidence.Attempt:
        region = REGION if trajectory == 1 else RERUN
        loop = None if iteration is None else evidence.Loop(region, trajectory, iteration)
        attempt = evidence.Attempt("d", "r", "plan", index, number, loop=loop)
        self.minute += 1
        name = f"loop{self.minute}"
        capsule = self.capsules / attempt.directory_name() / name / name
        capsule.mkdir(parents=True)
        (capsule / "capsule.yaml").write_text(
            f"run_id: {name}\ncreated_at: '2027-01-04T01:{self.minute:02}:00.000000Z'\n",
            encoding="utf-8")
        assert receipts.record(attempt, str(capsule), str(self.capsules), str(self.store))
        return attempt

    def forget(self, iteration: int, number: int) -> None:
        loop = evidence.Loop(REGION, 1, iteration)
        attempt = evidence.Attempt("d", "r", "plan", -1, number, loop=loop)
        shutil.rmtree(self.store / attempt.directory_name())

    def judge(self, *expected: tuple[str, int]) -> completeness.Report:
        return completeness.evaluate(
            completeness.Policy(expected=frozenset(expected or {("plan", -1)})),
            self.states, str(self.capsules), str(self.store), nova=self.nova, **RUN)


def _found(report: completeness.Report) -> set[tuple[str, int | None, int | None]]:
    return {(f.reason, f.iteration, f.try_number) for f in report.findings}


def test_every_loop_iteration_with_its_capsules_passes(tmp_path: Path) -> None:
    report = _LoopRun(tmp_path).judge()
    assert (report.verdict, report.findings) == (completeness.PASS, ())
    assert [(r.iteration, r.try_number) for r in report.evidence] == [
        (1, 1), (2, 1), (2, 2), (3, 1)]


@pytest.mark.parametrize("lost", [(2, 1), (2, 2), (3, 1)])
def test_a_missing_iteration_fails_and_is_named(tmp_path: Path, lost: tuple[int, int]) -> None:
    run = _LoopRun(tmp_path)
    run.forget(*lost)
    report = run.judge()
    assert report.verdict == completeness.FAIL
    assert _found(report) == {("missing_capsule", *lost)}


def test_an_iteration_that_the_scheduler_does_not_report_fails(tmp_path: Path) -> None:
    run = _LoopRun(tmp_path)
    run.states.pop()
    report = run.judge()
    assert report.verdict == completeness.FAIL
    assert _found(report) == {("unexpected_instance", 3, None)}


def test_mapped_tasks_in_a_loop_are_counted_per_iteration(tmp_path: Path) -> None:
    run = _LoopRun(tmp_path)
    shutil.rmtree(run.store)
    run.store.mkdir()
    run.states = []
    for iteration, count in ((1, 1), (2, 2)):  # an iteration can map over more items
        for index in range(count):
            run.add_loop(iteration, 1, index=index)
            # The REST answer gives the region of the expansion, not of the loop.
            run.states.append(
                completeness.TaskState("plan", index, 1, "success", iteration, EXPANSION))
    report = run.judge(("plan", 0), ("plan", 1))
    assert report.verdict == completeness.UNKNOWN
    assert [(f.reason, f.map_index, f.iteration) for f in report.findings] == [
        ("loop_region_unknown", 0, 1), ("loop_region_unknown", 0, 2),
        ("loop_region_unknown", 1, 2)]
    report = run.judge(("plan", 0))
    assert report.verdict == completeness.FAIL
    assert ("unexpected_instance", 1, 2) in {
        (f.reason, f.map_index, f.iteration) for f in report.findings}


def test_exchanged_iterations_are_never_a_pass(tmp_path: Path) -> None:
    """Capsules moved to each other's directories, with receipts that say so."""
    run = _LoopRun(tmp_path)
    first, third = (
        evidence.Attempt("d", "r", "plan", -1, 1, loop=evidence.Loop(REGION, 1, n))
        for n in (1, 3))
    shutil.rmtree(run.store / first.directory_name())
    shutil.rmtree(run.store / third.directory_name())
    here, there = (run.capsules / a.directory_name() for a in (first, third))
    here.rename(tmp_path / "x")
    there.rename(here)
    (tmp_path / "x").rename(there)
    for attempt, directory in ((first, here), (third, there)):
        (capsule,) = directory.glob("*/*")
        assert receipts.record(attempt, str(capsule), str(run.capsules), str(run.store))
    report = run.judge()
    assert report.verdict == completeness.UNKNOWN
    assert _found(report) == {("iterations_out_of_order", None, None)}


@pytest.mark.parametrize("tries", [1, 2])
def test_a_rerun_of_the_loop_is_unknown(tmp_path: Path, tries: int) -> None:
    """The scheduler reports iteration 3 once; its receipts are of two trajectories."""
    run = _LoopRun(tmp_path)
    for number in range(1, tries + 1):
        run.add_loop(3, number, trajectory=2)
    run.states[2] = replace(run.states[2], try_number=tries, region_id=RERUN)
    report = run.judge()
    assert report.verdict == completeness.UNKNOWN
    assert _found(report) == {("loop_rerun", None, None)}


def test_an_old_capsule_does_not_stand_in_for_a_rerun_that_lost_its_receipt(
    tmp_path: Path,
) -> None:
    run = _LoopRun(tmp_path)
    run.states[2] = replace(run.states[2], region_id=RERUN)
    report = run.judge()
    assert report.verdict == completeness.FAIL
    assert _found(report) == {("loop_rerun", None, None), ("missing_capsule", 3, 1)}
    assert (3, 1) not in {(r.iteration, r.try_number) for r in report.evidence}


@pytest.mark.parametrize("known", [0, 2])
def test_an_iteration_whose_region_is_not_known_is_never_a_pass(
    tmp_path: Path, known: int
) -> None:
    run = _LoopRun(tmp_path)
    run.states[known:] = [replace(s, region_id=None) for s in run.states[known:]]
    report = run.judge()
    assert report.verdict == completeness.UNKNOWN
    assert {(f.reason, f.iteration) for f in report.findings} == {
        ("loop_region_unknown", n) for n in range(known + 1, 4)}
    run.forget(3, 1)  # still said, and still a failure
    assert ("missing_capsule", 3, 1) in _found(run.judge())
    assert run.judge().verdict == completeness.FAIL


def test_exchanged_tries_of_two_iterations_are_never_a_pass(tmp_path: Path) -> None:
    """Iteration 2 has two tries; its second is exchanged with the first of iteration 3."""
    run = _LoopRun(tmp_path)
    one, two = (evidence.Attempt("d", "r", "plan", -1, number, loop=evidence.Loop(REGION, 1, n))
                for n, number in ((2, 2), (3, 1)))
    here, there = (run.capsules / a.directory_name() for a in (one, two))
    here.rename(tmp_path / "x")
    there.rename(here)
    (tmp_path / "x").rename(there)
    for attempt, directory in ((one, here), (two, there)):
        shutil.rmtree(run.store / attempt.directory_name())
        (capsule,) = directory.glob("*/*")
        assert receipts.record(attempt, str(capsule), str(run.capsules), str(run.store))
    report = run.judge()
    assert report.verdict == completeness.UNKNOWN
    assert _found(report) == {("iterations_out_of_order", None, None)}


def test_a_report_for_a_task_log_has_a_limited_size(tmp_path: Path) -> None:
    """50 iterations of 1000 tries each: every finding counts, not every one is written."""
    run = _Run(tmp_path)
    shutil.rmtree(run.store)
    run.store.mkdir()
    states = [completeness.TaskState("plan", -1, 1000, "success", n, REGION)
              for n in range(1, 51)]
    states.append(completeness.TaskState("late", -1, 1, "running"))
    report = completeness.evaluate(
        completeness.Policy(expected=frozenset({("plan", -1), ("late", -1)})),
        states, str(run.capsules), str(run.store), nova=run.nova, **RUN)
    assert report.verdict == completeness.FAIL
    assert len(report.findings) > 50_000
    written: Any = report.to_dict()
    assert len(json.dumps(written)) < 200_000
    assert len(written["findings"]) + written["findings_omitted"] == len(report.findings)
    assert written["evidence_omitted"] == 0
    # What makes the verdict comes first, so that a cut list still explains it.
    assert {f["reason"] for f in written["findings"]} == {"missing_capsule"}


def test_a_short_report_is_written_whole(tmp_path: Path) -> None:
    written: Any = _LoopRun(tmp_path).judge().to_dict()
    assert (written["findings_omitted"], written["evidence_omitted"]) == (0, 0)
    assert len(written["evidence"]) == 4


def test_a_receipt_without_its_iteration_is_unknown(tmp_path: Path) -> None:
    run = _LoopRun(tmp_path)
    run.forget(3, 1)
    run.add_loop(None, 1)  # as an older copy of this package writes it
    report = run.judge()
    assert report.verdict == completeness.UNKNOWN
    assert _found(report) == {("loop_unknown", None, 1)}


def test_iterations_without_the_schedulers_word_are_never_a_pass(tmp_path: Path) -> None:
    run = _LoopRun(tmp_path)
    run.states = [completeness.TaskState("plan", -1, 1, "success")]
    report = run.judge()
    assert report.verdict == completeness.UNKNOWN
    assert {f.reason for f in report.findings} == {"loop_unknown"}


def test_the_iteration_comes_from_the_rest_pages(tmp_path: Path) -> None:
    run = _LoopRun(tmp_path)
    page = _page(run, 0, 3)
    for item in page["task_instances"]:
        iteration = item.pop("iteration")
        item.update(in_loop=True, loop_iteration={"loop_id": "refine", "iteration": iteration})
    assert completeness.task_states([page], **RUN) == tuple(run.states)
    for region in ("x", 7, [], ""):
        broken = {**page, "task_instances": [
            {**item, "region_id": region} for item in page["task_instances"]]}
        assert completeness.task_states([broken], **RUN) is None, region
    for item in page["task_instances"]:
        item.pop("region_id")  # Airflow leaves it out where there is none
    states = completeness.task_states([page], **RUN)
    assert states is not None and {s.region_id for s in states} == {None}
    for bad in (None, 2, {}, {"iteration": 0}, {"iteration": "1"}, {"iteration": True}):
        page["task_instances"][1]["loop_iteration"] = bad
        assert completeness.task_states([page], **RUN) is None, bad
