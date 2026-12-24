"""Online scores as offline assurance outcomes: anything not shown is unknown, never a pass."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.assure.alarm import AlarmError, AlarmVerdict
from novafabric.interop.mlflow_outcomes import score_window, window_alarm
from novafabric.interop.mlflow_scores import ScoreReceipt, score_receipt

BASELINE = [1] * 20


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def capsule(tmp_path: Path, number: int) -> Path:
    directory = tmp_path / f"capsule-{number}"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": f"01HZY000000000000000000{number:03d}", "status": "success"}),
        encoding="utf-8",
    )
    return directory


def receipt(
    directory: Path,
    *values: Any,
    version: str | None = "v3",
    trace: str = "a",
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
    return score_receipt(
        directory,
        "tr-" + trace * 32,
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
