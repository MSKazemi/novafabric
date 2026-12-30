"""The drift trigger over saved score receipts: offline, explicit, and never a pass."""

from __future__ import annotations

import hashlib
import json
import socket
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from novafabric.assure.baseline import BaselinePin, baseline_run_from_capsule, pin_baseline
from novafabric.interop.mlflow_outcomes import WindowSelection, score_window
from novafabric.interop.mlflow_scores import ScoreReceipt, score_receipt
from novafabric.interop.mlflow_trigger import (
    TriggerError,
    TriggerPolicy,
    TriggerReport,
    evaluate_trigger,
    write_trigger_report,
)
from novafabric.otel.genai_emitter import run_span_ids

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
NOW = datetime.now(timezone.utc)
AS_OF = NOW + timedelta(minutes=5)
MADE = NOW - timedelta(hours=1)


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def run_id(number: int) -> str:
    return f"01HZY000000000000000000{number:03d}"


def capsule(root: Path, number: int, **extra: Any) -> Path:
    directory = root / f"capsule-{number}"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": run_id(number), "status": "success", **extra}),
        encoding="utf-8",
    )
    return directory


def _trace_of(directory: Path) -> str:
    return "tr-" + hashlib.sha256(directory.name.encode()).hexdigest()[:32]


def score(
    value: Any,
    *,
    source: str = "CODE",
    who: str = "exact-match",
    made: datetime | None = MADE,
    edited: datetime | None = None,
    number: int = 0,
) -> Any:
    return SimpleNamespace(
        assessment_id=f"a-{number}",
        name="correct",
        source=SimpleNamespace(source_type=source, source_id=who),
        feedback=SimpleNamespace(value=value, error=None),
        rationale=None,
        span_id=None,
        valid=True,
        create_time_ms=None if made is None else int(made.timestamp() * 1000),
        last_update_time_ms=None if edited is None else int(edited.timestamp() * 1000),
    )


def receipt(directory: Path, *scores: Any, trace: str | None = None) -> ScoreReceipt:
    client = SimpleNamespace(
        get_trace=lambda _id: SimpleNamespace(info=SimpleNamespace(assessments=list(scores)))
    )
    return score_receipt(
        directory,
        trace or _trace_of(directory),
        client=client,
        scorer_versions={"correct": "v3"},
    )


class World:
    """A pinned baseline capsule and *count* scored runs."""

    def __init__(self, root: Path, *values: bool) -> None:
        self.root = root
        golden = capsule(root, 900)
        run = baseline_run_from_capsule(run_id(900), golden)
        self.pin: BaselinePin = pin_baseline(
            "base-1", [run], "goal", pinned_at="2026-01-01T00:00:00Z"
        )
        self.golden = {run_id(900): golden}
        self.runs = [capsule(root, n) for n in range(len(values))]
        self.receipts = [
            receipt(d, score(v)) for d, v in zip(self.runs, values, strict=True)
        ]

    def policy(self, **changes: Any) -> TriggerPolicy:
        fields: dict[str, Any] = {
            "score_name": "correct",
            "scorer_version": "v3",
            "source_type": "CODE",
            "scorer": "exact-match",
            "max_score_age_seconds": 86_400,
            "as_of": AS_OF,
            "baseline_id": "base-1",
            "baseline_outcomes": [1] * 20,
            "min_evaluated": 4,
            # Far apart, so that a few runs already decide.
            "p0": 0.9,
            "p1": 0.4,
        }
        return TriggerPolicy(**(fields | changes))

    def evaluate(
        self,
        policy: TriggerPolicy | None = None,
        *,
        runs: list[Path] | None = None,
        receipts: list[ScoreReceipt] | None = None,
        selection: WindowSelection | None | str = "all",
        **kwargs: Any,
    ) -> TriggerReport:
        listed = self.runs if runs is None else runs
        if selection == "all":
            selection = WindowSelection(rule="every run", candidates=len(listed))
        return evaluate_trigger(
            listed,
            self.receipts if receipts is None else receipts,
            policy or self.policy(),
            baseline_pin=self.pin,
            baseline_capsules=self.golden,
            selection=selection,  # type: ignore[arg-type]
            **kwargs,
        )


def _files(root: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_every_rule_met_is_quiet(tmp_path: Path) -> None:
    world = World(tmp_path, True, True, True, True)
    report = world.evaluate()

    assert (report.state, report.reasons, report.plan) == ("quiet", (), ())
    assert report.coverage.evaluated == 4 and report.coverage.unknown == 0
    assert report.coverage.pass_rate_among_evaluated_runs == 1.0
    assert report.coverage.runs_without_a_capsule is None  # not knowable, not zero
    assert report.authenticity == "unauthenticated"
    assert report.scorer_version_basis == "declared"
    assert report.freshness.watermark == report.freshness.newest_score_time
    assert [r.binding for r in report.runs] == ["asserted"] * 4
    # What was checked and what was not, both stated.
    assert "baseline_pin" in report.checked and "score_age" in report.checked
    assert {"mlflow_not_read", "receipt_authenticity", "offline_checks_not_run"} <= set(
        report.not_checked
    )
    text = report.model_dump_json()
    for word in ("healthy", '"pass"', "passed_check"):
        assert word not in text


def test_a_run_without_a_receipt_is_insufficient(tmp_path: Path) -> None:
    world = World(tmp_path, True, True, True, True)
    extra = capsule(tmp_path, 50)
    report = world.evaluate(runs=[*world.runs, extra])

    assert report.state == "insufficient_evidence"
    assert "unknown_runs" in report.reasons
    assert report.coverage.unknown_by_reason == {"no_receipt": 1}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"selection": None}, "selection_not_stated"),
        ({"runs": slice(0, 4)}, "scored_runs_not_listed"),
        ({"policy": {"min_evaluated": 6}}, "too_few_evaluated"),
    ],
)
def test_a_window_that_cannot_be_quiet(
    tmp_path: Path, change: dict[str, Any], reason: str
) -> None:
    world = World(tmp_path, True, True, True, True, True)
    kwargs: dict[str, Any] = {}
    if "selection" in change:
        kwargs["selection"] = None
    if "runs" in change:
        kwargs["runs"] = world.runs[change["runs"]]
    if "policy" in change:
        kwargs["policy"] = world.policy(**change["policy"])
    report = world.evaluate(**kwargs)

    assert (report.state, report.reasons) == ("insufficient_evidence", (reason,))


def test_failures_trigger_with_unknowns_and_print_a_plan_that_is_not_run(
    tmp_path: Path,
) -> None:
    world = World(tmp_path, False, False, False, False, False)
    extra = capsule(tmp_path, 50)
    before = _files(tmp_path)

    report = world.evaluate(runs=[*world.runs, extra])

    assert report.state == "triggered" and report.alarm.fired
    assert report.coverage.failed == 5 and report.coverage.unknown == 1
    plan = {entry.check: entry for entry in report.plan}
    assert plan["canary"].status == "planned" and "program changes only" in plan["canary"].note
    assert plan["model_change"].status == "not_supported"
    assert plan["model_change"].command is None
    assert _files(tmp_path) == before


def test_an_old_score_edited_yesterday_is_still_old(tmp_path: Path) -> None:
    world = World(tmp_path, True, True, True, True)
    old = score(False, made=NOW - timedelta(days=3), edited=NOW - timedelta(minutes=1))
    world.receipts[0] = receipt(world.runs[0], old)

    report = world.evaluate()

    assert report.coverage.unknown_by_reason == {"old_score": 1}
    assert report.coverage.failed == 0 and report.state == "insufficient_evidence"


@pytest.mark.parametrize(
    ("made", "reason"),
    [
        (None, "no_score_time"),
        (NOW + timedelta(hours=1), "future_score"),
        (NOW - timedelta(days=2), "old_score"),
    ],
)
def test_a_score_time_that_cannot_be_used(
    tmp_path: Path, made: datetime | None, reason: str
) -> None:
    world = World(tmp_path, True, True, True, True)
    world.receipts[0] = receipt(world.runs[0], score(True, made=made))
    report = world.evaluate()
    assert report.coverage.unknown_by_reason == {reason: 1}


@pytest.mark.parametrize(
    "other", [{"source": "HUMAN", "who": "rev@example.test"}, {"who": "another-scorer"}]
)
def test_another_source_under_the_same_name_does_not_stand_in(
    tmp_path: Path, other: dict[str, Any]
) -> None:
    world = World(tmp_path, True, True, True, True)
    world.receipts[0] = receipt(world.runs[0], score(True, **other))

    report = world.evaluate()

    assert report.coverage.unknown_by_reason == {"source_mismatch": 1}
    assert report.state == "insufficient_evidence"
    assert "example.test" not in report.model_dump_json()


def test_a_judge_failure_beside_another_source_still_counts(tmp_path: Path) -> None:
    world = World(tmp_path, True, True, True, True)
    world.receipts[0] = receipt(
        world.runs[0], score(False), score(True, who="another-scorer", number=1)
    )
    assert world.evaluate().coverage.failed == 1


def test_a_receipt_without_score_times_loads_with_an_unknown_age(tmp_path: Path) -> None:
    world = World(tmp_path, True, True, True, True)
    old = world.receipts[0].model_dump(mode="json")
    old["schema_version"] = "0.1.0"
    for entry in old["scores"]:
        del entry["create_time_ms"], entry["last_update_time_ms"]
    world.receipts[0] = ScoreReceipt.model_validate(old)

    report = world.evaluate()

    assert world.receipts[1].schema_version == "0.2.0"
    assert report.coverage.unknown_by_reason == {"no_score_time": 1}
    # The alarm without a policy keeps its behaviour: age is not looked at there.
    window = score_window(world.runs, world.receipts, name="correct", scorer_version="v3")
    assert window.unknown == 0


def test_the_same_evidence_twice_is_one_id_and_nothing_new(tmp_path: Path) -> None:
    world = World(tmp_path, False, False, False, False)
    first = world.evaluate()
    later = world.policy(as_of=AS_OF + timedelta(hours=1))
    second = world.evaluate(later, previous=first)

    assert first.state == "triggered"
    assert second.trigger_id == first.trigger_id
    assert (second.state, second.reasons, second.plan) == (
        "insufficient_evidence", ("no_new_evidence",), (),
    )
    # A third call against the second report is still nothing new.
    assert world.evaluate(later, previous=second).reasons == ("no_new_evidence",)


def test_scores_the_previous_report_could_not_evaluate_are_not_old_news(
    tmp_path: Path,
) -> None:
    world = World(tmp_path, False, False, False, False, False)
    without_times = []
    for taken in world.receipts:
        old = taken.model_dump(mode="json")
        old["schema_version"] = "0.1.0"
        for entry in old["scores"]:
            del entry["create_time_ms"], entry["last_update_time_ms"]
        without_times.append(ScoreReceipt.model_validate(old))
    first = world.evaluate(receipts=without_times)
    assert first.coverage.unknown_by_reason == {"no_score_time": 5}

    # Saved again: the same scores, with their times.
    second = world.evaluate(previous=first)

    assert (second.state, second.reasons) == ("triggered", ())
    assert second.plan
    assert world.evaluate(previous=second).reasons == ("no_new_evidence",)


@pytest.mark.parametrize("late", ["older_score", "edited_in_place"])
def test_evidence_the_previous_report_did_not_hold_is_new_whatever_its_time(
    tmp_path: Path, late: str
) -> None:
    world = World(tmp_path, True, True, True, True, True)
    first = world.evaluate(receipts=world.receipts[:4])
    if late == "older_score":
        # An asynchronous judge: saved now, made before the newest score seen.
        world.receipts[4] = receipt(
            world.runs[4], score(False, made=MADE - timedelta(hours=1))
        )
    else:
        world.receipts[4] = world.receipts[4]
        world.receipts[0] = receipt(world.runs[0], score(False, edited=NOW))

    second = world.evaluate(previous=first)

    assert "no_new_evidence" not in second.reasons
    assert second.trigger_id != first.trigger_id and second.coverage.failed == 1


def test_a_previous_report_of_another_policy_holds_nothing_back(tmp_path: Path) -> None:
    world = World(tmp_path, False, False, False, False)
    first = world.evaluate()
    second = world.evaluate(world.policy(max_score_age_seconds=43_200), previous=first)
    assert second.state == "triggered"
    assert second.reasons == ("previous_policy_differs",)


@pytest.mark.parametrize(
    "breaking", ["changed_capsule", "missing_capsule", "other_id"]
)
def test_a_baseline_pin_that_does_not_verify_is_refused(tmp_path: Path, breaking: str) -> None:
    world = World(tmp_path, True)
    policy = world.policy()
    if breaking == "changed_capsule":
        (world.golden[run_id(900)] / "stdout.txt").write_text("changed")
    elif breaking == "missing_capsule":
        world.golden = {}
    else:
        policy = world.policy(baseline_id="base-2")
    with pytest.raises(TriggerError, match="baseline"):
        world.evaluate(policy)


@pytest.mark.parametrize("state", [True, False])
def test_no_socket_no_process_and_no_capsule_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: bool
) -> None:
    world = World(tmp_path, state, state, state, state)
    before = _files(tmp_path)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the trigger must not connect or start anything")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    world.evaluate()
    assert _files(tmp_path) == before


@pytest.mark.parametrize("kind", ["derived", "recorded", "asserted"])
def test_how_a_trace_is_bound_to_its_run_is_stated(tmp_path: Path, kind: str) -> None:
    directory = capsule(tmp_path, 1)
    trace = "tr-" + "b" * 32
    if kind == "derived":
        trace = "tr-" + run_span_ids(run_id(1))[0]
    elif kind == "recorded":
        call = {"model_call_id": "c0", "extensions": {"io.novafabric.mlflow": {"trace_id": trace}}}
        (directory / "model-calls.jsonl").write_text(json.dumps(call) + "\n")

    window = score_window(
        [directory],
        [receipt(directory, score(True), trace=trace)],
        name="correct",
        scorer_version="v3",
    )

    assert [run.binding for run in window.runs] == [kind]
    assert [run.outcome for run in window.runs] == [True]


def test_more_runs_than_the_cap_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import novafabric.interop.mlflow_trigger as trigger

    world = World(tmp_path, True, True)
    for name in ("MAX_RUNS", "MAX_RECEIPTS", "MAX_SCORES", "MAX_RECEIPT_BYTES"):
        with monkeypatch.context() as patch:
            patch.setattr(trigger, name, 1)
            with pytest.raises(TriggerError, match="too many|too large"):
                world.evaluate()


def test_bad_input_is_one_named_error(tmp_path: Path) -> None:
    world = World(tmp_path, True)
    with pytest.raises(TriggerError):
        world.evaluate(runs=[], selection=None)
    with pytest.raises(TriggerError):
        world.evaluate(runs=[world.runs[0], world.runs[0]])
    with pytest.raises(TriggerError):
        world.evaluate(world.policy(p0=0.4, p1=0.9))


@pytest.mark.parametrize(
    "change",
    [
        {"as_of": datetime(2026, 1, 1)},
        {"max_score_age_seconds": 0},
        {"min_evaluated": 0},
        {"baseline_outcomes": []},
        {"baseline_outcomes": [2]},
        {"scorer": "unknown"},
        {"source_type": "unknown"},
        {"scorer_version": "unknown"},
        {"score_name": ""},
        {"healthy": True},
    ],
)
def test_a_policy_that_would_hide_something_is_refused(
    tmp_path: Path, change: dict[str, Any]
) -> None:
    world = World(tmp_path, True)
    with pytest.raises(ValidationError):
        world.policy(**change)


def test_the_report_is_written_once_and_never_into_a_capsule(tmp_path: Path) -> None:
    world = World(tmp_path, True, True, True, True)
    report = world.evaluate()
    path = tmp_path / "trigger.json"

    assert write_trigger_report(report, path) == path
    assert TriggerReport.model_validate_json(path.read_text()) == report
    assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(TriggerError):
        write_trigger_report(report, path)
    with pytest.raises(TriggerError, match="capsule"):
        write_trigger_report(report, world.runs[0] / "trigger.json")
    (tmp_path / "link").symlink_to(world.runs[0])
    with pytest.raises(TriggerError, match="capsule"):
        write_trigger_report(report, tmp_path / "link" / "trigger.json")
    # A sealed capsule is one with or without its capsule.yaml.
    (tmp_path / "sealed" / ".seal").mkdir(parents=True)
    with pytest.raises(TriggerError, match="capsule"):
        write_trigger_report(report, tmp_path / "sealed" / "trigger.json")


_MODELS = {
    "mlflow-trigger-policy": TriggerPolicy,
    "mlflow-trigger-report": TriggerReport,
    "mlflow-score-receipt": ScoreReceipt,
}


def _fixtures(kind: str) -> list[Any]:
    return [
        pytest.param(model, path, id=f"{folder}-{path.stem}")
        for folder, model in _MODELS.items()
        for path in sorted((FIXTURES / folder / kind).glob("*.json"))
    ]


@pytest.mark.parametrize(("model", "path"), _fixtures("valid"))
def test_valid_fixtures_load(model: Any, path: Path) -> None:
    model.model_validate_json(path.read_text())


@pytest.mark.parametrize(("model", "path"), _fixtures("invalid"))
def test_invalid_fixtures_are_refused(model: Any, path: Path) -> None:
    with pytest.raises(ValidationError):
        model.model_validate_json(path.read_text())


@pytest.mark.parametrize("folder", sorted(_MODELS))
def test_there_are_fixtures_of_both_kinds(folder: str) -> None:
    assert list((FIXTURES / folder / "valid").glob("*.json"))
    assert list((FIXTURES / folder / "invalid").glob("*.json"))
