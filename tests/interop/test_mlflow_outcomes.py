"""Online scores as offline assurance outcomes: anything not shown is unknown, never a pass."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.assure.alarm import AlarmError, AlarmVerdict
from novafabric.interop.mlflow_feedback import import_feedback
from novafabric.interop.mlflow_outcomes import WindowSelection, score_window, window_alarm
from novafabric.interop.mlflow_scores import (
    ScoreReceipt,
    check_score_receipt,
    score_receipt,
)

BASELINE = [1] * 20
GUIDE = Path(__file__).resolve().parents[2] / "docs" / "integrations" / "mlflow.md"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def capsule(tmp_path: Path, number: int, **extra: Any) -> Path:
    directory = tmp_path / f"capsule-{number}"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump(
            {"run_id": f"01HZY000000000000000000{number:03d}", "status": "success", **extra}
        ),
        encoding="utf-8",
    )
    return directory


def receipt(
    directory: Path,
    *values: Any,
    version: str | None = "v3",
    trace: str | None = None,
) -> ScoreReceipt:
    """A real receipt from a stand-in client, one assessment per value."""
    assessments = [
        SimpleNamespace(
            assessment_id=f"a-{index}",
            name="correct",
            source=SimpleNamespace(source_type="CODE", source_id="exact-match"),
            feedback=SimpleNamespace(value=value, error=None),
            rationale=None,
            span_id=None,
            valid=True,
        )
        for index, value in enumerate(values)
    ]
    client = SimpleNamespace(
        get_trace=lambda _id: SimpleNamespace(info=SimpleNamespace(assessments=assessments))
    )
    # One trace per capsule unless a test names one: a shared trace is refused.
    trace_id = trace * 32 if trace else hashlib.sha256(directory.name.encode()).hexdigest()[:32]
    return score_receipt(
        directory,
        "tr-" + trace_id,
        client=client,
        scorer_versions={} if version is None else {"correct": version},
    )


def window(capsules: list[Path], receipts: list[ScoreReceipt], **kwargs: Any) -> Any:
    return score_window(capsules, receipts, name="correct", scorer_version="v3", **kwargs)


def test_passes_and_failures_become_outcomes_in_capsule_order(tmp_path: Path) -> None:
    runs = [capsule(tmp_path, 1), capsule(tmp_path, 2)]
    result = window(runs, [receipt(runs[1], False), receipt(runs[0], True)])

    assert result.outcomes == (1, 0)
    assert (result.expected, result.unknown) == (2, 0)


def test_every_run_passing_reads_as_no_regression(tmp_path: Path) -> None:
    runs = [capsule(tmp_path, n) for n in range(20)]
    result = window(runs, [receipt(run, True) for run in runs])

    assert window_alarm(result, BASELINE).verdict is AlarmVerdict.no_regression


def test_failures_fire_even_when_other_runs_are_unknown(tmp_path: Path) -> None:
    runs = [capsule(tmp_path, n) for n in range(21)]
    result = window(runs, [receipt(run, False) for run in runs[:20]])

    alarm = window_alarm(result, BASELINE)
    assert result.unknown == 1
    assert alarm.verdict is AlarmVerdict.regression and alarm.fired


def test_one_missing_score_stops_a_no_regression_verdict(tmp_path: Path) -> None:
    runs = [capsule(tmp_path, n) for n in range(21)]
    result = window(runs, [receipt(run, True) for run in runs[:20]])

    alarm = window_alarm(result, BASELINE)
    assert result.runs[-1].reason == "no_receipt"
    assert alarm.verdict is AlarmVerdict.inconclusive and not alarm.fired


def test_no_receipts_at_all_is_inconclusive(tmp_path: Path) -> None:
    result = window([capsule(tmp_path, 1)], [])

    alarm = window_alarm(result, BASELINE)
    assert result.outcomes == ()
    assert (alarm.verdict, alarm.window_n) == (AlarmVerdict.inconclusive, 0)
    with pytest.raises(AlarmError):
        window_alarm(result, [])


@pytest.mark.parametrize(
    ("values", "version", "reason"),
    [
        ((), "v3", "no_score"),
        ((True,), "v2", "scorer_version_mismatch"),
        ((True,), None, "scorer_version_mismatch"),
        ((0.9,), "v3", "not_boolean"),
        ((True, "yes"), "v3", "not_boolean"),
    ],
)
def test_unusable_scores_are_unknown(
    tmp_path: Path, values: tuple[Any, ...], version: str | None, reason: str
) -> None:
    run = capsule(tmp_path, 1)
    [outcome] = window([run], [receipt(run, *values, version=version)]).runs

    assert (outcome.outcome, outcome.reason) == (None, reason)


def test_a_failure_is_not_hidden_by_a_pass_or_an_unusable_score(tmp_path: Path) -> None:
    run = capsule(tmp_path, 1)

    assert window([run], [receipt(run, True, False, 0.5)]).outcomes == (0,)


def test_second_trace_without_the_score_makes_the_run_unknown(tmp_path: Path) -> None:
    run = capsule(tmp_path, 1)
    result = window([run], [receipt(run, True), receipt(run, trace="b")])

    assert result.outcomes == ()


def test_old_receipt_changed_capsule_and_bad_capsule_are_unknown(tmp_path: Path) -> None:
    run = capsule(tmp_path, 1)
    taken = receipt(run, True)
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    assert window([run], [taken], not_before=later).runs[0].reason == "old_receipt"

    (run / "extra.txt").write_text("changed", encoding="utf-8")
    assert window([run], [taken]).runs[0].reason == "capsule_changed"

    empty = tmp_path / "empty"
    empty.mkdir()
    assert window([empty], [taken]).runs[0].reason == "capsule_unusable"


def test_ambiguous_requests_are_refused(tmp_path: Path) -> None:
    run = capsule(tmp_path, 1)
    with pytest.raises(ValueError, match="twice"):
        window([run, run], [])
    with pytest.raises(ValueError, match="scorer_version"):
        score_window([run], [], name="correct", scorer_version="unknown")
    with pytest.raises(ValueError, match="UTC offset"):
        window([run], [], not_before=datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="no capsule"):
        window([], [])


def test_runs_picked_after_the_scores_show_in_the_window_and_the_alarm(tmp_path: Path) -> None:
    runs = [capsule(tmp_path, n) for n in range(22)]
    receipts = [receipt(run, index < 20) for index, run in enumerate(runs)]

    silent = window(runs[:20], receipts)
    alarm = window_alarm(silent, BASELINE)
    assert (silent.selection, silent.scored_not_listed) == (None, 2)
    # The scores alone cannot show the picking, so the verdict stays; the numbers show it.
    assert alarm.verdict is AlarmVerdict.no_regression
    assert alarm.population == {
        "expected": 20, "unknown": 0, "scored_not_listed": 2, "selection": "unknown",
    }

    stated = WindowSelection(rule="runs of one day", candidates=22, left_out={"score too low": 2})
    alarm = window_alarm(window(runs[:20], receipts, selection=stated), BASELINE)
    assert alarm.population is not None
    assert alarm.population["selection"] == {
        "rule": "runs of one day", "candidates": 22, "left_out": {"score too low": 2},
    }


def test_the_population_is_kept_when_nothing_has_an_outcome(tmp_path: Path) -> None:
    alarm = window_alarm(window([capsule(tmp_path, 1)], []), BASELINE)

    assert alarm.population is not None
    assert (alarm.population["expected"], alarm.population["unknown"]) == (1, 1)


def test_a_listed_run_that_cannot_be_read_is_not_counted_as_not_listed(tmp_path: Path) -> None:
    run = capsule(tmp_path, 1)
    run = run.rename(tmp_path / "01HZY000000000000000000001")
    taken = receipt(run, True)
    (run / "capsule.yaml").unlink()

    result = window([run], [taken])
    assert (result.runs[0].reason, result.scored_not_listed) == ("capsule_unusable", 0)


def test_a_selection_that_does_not_add_up_or_says_nothing_is_refused(tmp_path: Path) -> None:
    run = capsule(tmp_path, 1)
    with pytest.raises(ValueError, match="does not add up"):
        window([run], [], selection=WindowSelection(rule="all", candidates=3))
    for bad in (
        {"rule": "  ", "candidates": 1},
        {"rule": "all", "candidates": 0},
        {"rule": "all", "candidates": 1, "left_out": {"x": 0}},
    ):
        with pytest.raises(ValueError):
            WindowSelection.model_validate(bad)


def test_a_replay_that_ran_nothing_is_unknown_and_never_a_pass(tmp_path: Path) -> None:
    modes = ("forensic", "semantic", "exact", "intervention", "", 7, "mocked")
    original = "01HZY0000000000000000000ZZ"
    runs = [
        capsule(tmp_path, n, replay_mode=mode, replay_of_run_id=original)
        for n, mode in enumerate(modes)
    ]
    runs.append(capsule(tmp_path, 90, replay_of_run_id=original))
    result = window(runs, [receipt(run, True) for run in runs])

    reasons = [run.reason for run in result.runs]
    unsupported = "replay_mode_unsupported"
    assert reasons == [unsupported] * 6 + [None, unsupported]
    assert result.outcomes == (1,)
    assert window_alarm(result, BASELINE).verdict is AlarmVerdict.inconclusive


def replay(tmp_path: Path, number: int, source: Path, **extra: Any) -> Path:
    """The capsule a mocked replay of *source* leaves: the same recorded responses."""
    of = yaml.safe_load((source / "capsule.yaml").read_text(encoding="utf-8"))["run_id"]
    return capsule(tmp_path, number, replay_mode="mocked", replay_of_run_id=of, **extra)


def test_replaying_one_recording_many_times_is_not_many_passes(tmp_path: Path) -> None:
    source = capsule(tmp_path, 1)
    runs = [replay(tmp_path, n + 100, source) for n in range(20)]
    result = window(runs, [receipt(run, True) for run in runs])

    assert {(r.outcome, r.reason) for r in result.runs} == {(None, "recording_reused")}
    alarm = window_alarm(result, BASELINE)
    assert (alarm.verdict, alarm.window_n) == (AlarmVerdict.inconclusive, 0)


def test_a_run_and_a_replay_of_its_replay_hold_one_recording(tmp_path: Path) -> None:
    source = capsule(tmp_path, 1)
    first = replay(tmp_path, 2, source)
    runs = [source, first, replay(tmp_path, 3, first)]
    result = window(runs, [receipt(run, True) for run in runs])

    assert [r.reason for r in result.runs] == ["recording_reused"] * 3


def test_a_failure_of_a_replayed_recording_still_counts(tmp_path: Path) -> None:
    source = capsule(tmp_path, 1)
    runs = [source, replay(tmp_path, 2, source)]
    result = window(runs, [receipt(source, True), receipt(runs[1], False)])

    assert [(r.outcome, r.reason) for r in result.runs] == [
        (None, "recording_reused"),
        (False, None),
    ]


def test_one_replay_of_each_of_several_recordings_passes(tmp_path: Path) -> None:
    runs = [replay(tmp_path, n + 100, capsule(tmp_path, n)) for n in range(20)]
    result = window(runs, [receipt(run, True) for run in runs])

    assert window_alarm(result, BASELINE).verdict is AlarmVerdict.no_regression


def test_a_replay_that_ran_nothing_does_not_spend_the_recording(tmp_path: Path) -> None:
    source = capsule(tmp_path, 1)
    read_only = capsule(
        tmp_path, 2, replay_mode="forensic", replay_of_run_id="01HZY000000000000000000001"
    )
    result = window([source, read_only], [receipt(source, True), receipt(read_only, True)])

    assert [r.reason for r in result.runs] == [None, "replay_mode_unsupported"]


def _not_detected() -> str:
    section = GUIDE.read_text(encoding="utf-8").split("## Regression alarm over saved receipts")[1]
    return " ".join(section.split("\n## ")[0].split("Not detected:")[1].split())


def test_a_feedback_loop_is_not_detected_and_the_guide_says_so(tmp_path: Path) -> None:
    """Each run used the outputs that the scorer liked before. The receipts do not hold that."""
    first = [capsule(tmp_path, n) for n in range(20)]
    second = [
        capsule(tmp_path, n + 100, command=["agent", "--examples-from", first[n].name])
        for n in range(20)
    ]
    plain = window_alarm(window(first, [receipt(r, True) for r in first]), BASELINE)
    looped = window_alarm(window(second, [receipt(r, True) for r in second]), BASELINE)

    assert looped == plain  # nothing distinguishes them
    assert looped.population is not None and looped.population["selection"] == "unknown"
    assert "feedback loop" in _not_detected()


def test_stale_context_is_not_detected_and_the_guide_says_so(tmp_path: Path) -> None:
    """The scorer passed an answer built on an old document. A pass stays a pass."""
    run = capsule(tmp_path, 1)
    (run / "vector_retrievals.jsonl").write_text(
        '{"index_version":"2020-01-01","document":"replaced since"}\n', encoding="utf-8"
    )
    result = window([run], [receipt(run, True)])

    assert [(r.outcome, r.reason) for r in result.runs] == [(True, None)]
    assert "stale context" in _not_detected()


def test_one_trace_cannot_vouch_for_several_runs(tmp_path: Path) -> None:
    runs = [capsule(tmp_path, n) for n in range(20)]
    result = window(runs, [receipt(run, True, trace="a") for run in runs])

    assert {(r.outcome, r.reason) for r in result.runs} == {(None, "trace_reused")}
    alarm = window_alarm(result, BASELINE)
    assert (alarm.verdict, alarm.window_n) == (AlarmVerdict.inconclusive, 0)


def test_a_trace_also_used_for_an_unlisted_run_vouches_for_neither(tmp_path: Path) -> None:
    runs = [capsule(tmp_path, 1), capsule(tmp_path, 2)]
    [outcome] = window(runs[:1], [receipt(run, True, trace="a") for run in runs]).runs

    assert (outcome.outcome, outcome.reason) == (None, "trace_reused")


def test_a_failure_on_a_shared_trace_still_counts(tmp_path: Path) -> None:
    runs = [capsule(tmp_path, 1), capsule(tmp_path, 2)]
    result = window(runs, [receipt(run, False, trace="a") for run in runs])

    assert result.outcomes == (0, 0)


class _ReadOnlyClient:
    """Answers ``get_trace`` and nothing else, so no judge can be started through it."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def get_trace(self, trace_id: str) -> Any:
        self.asked.append(trace_id)
        return SimpleNamespace(info=SimpleNamespace(assessments=[]))

    #: ``MlflowClient`` has it; it is read to refuse Databricks and is no call.
    tracking_uri = "http://127.0.0.1:5000"

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected MLflow client call: {name}")


def test_reading_scores_calls_nothing_but_get_trace(tmp_path: Path) -> None:
    run, client, trace = capsule(tmp_path, 1), _ReadOnlyClient(), "tr-" + "c" * 32

    taken = score_receipt(run, trace, client=client)
    check_score_receipt(taken, client=client)
    import_feedback(run, trace, client=client, sources=("human", "judge", "code"))

    assert client.asked == [trace] * 3


def test_the_guide_says_that_judges_cost_money_and_are_never_started(tmp_path: Path) -> None:
    section = GUIDE.read_text(encoding="utf-8").split("## Judge cost")[1].split("\n## ")[0]
    text = " ".join(section.split())

    assert "NovaFabric never registers, starts or calls a judge" in text
    assert "you turn it on in MLflow" in text
    assert "cannot limit" in text
