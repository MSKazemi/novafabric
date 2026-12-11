"""A list or object inside an alarm window is bad input, not a crash (ADR-0147 D4).

``alarm._validate`` collected the invalid outcomes into a set. A JSON window can hold a
list or an object, which cannot be hashed, so the set raised ``TypeError``. That is not an
``AlarmError``, so ``nova assure-alarm check`` printed a traceback instead of exiting 2.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.assure.alarm import AlarmError, AlarmVerdict, evaluate
from novafabric.cli.main import app

runner = CliRunner()


@pytest.mark.parametrize(
    "bad",
    [[1], {"pass": 1}, [[0, 1]]],
    ids=["list", "object", "nested-list"],
)
def test_an_unhashable_outcome_is_an_alarm_error(bad: object) -> None:
    window = [1, 0, bad]

    with pytest.raises(AlarmError, match="window_outcomes must contain only 0 or 1"):
        evaluate([1, 1, 1], window)  # type: ignore[list-item]


def test_the_error_names_each_bad_value_once() -> None:
    with pytest.raises(AlarmError) as info:
        evaluate([1, 2, 2, [3]], [1])  # type: ignore[list-item]

    message = str(info.value)
    assert message.count("2") == 1
    assert "[3]" in message


def test_valid_outcomes_still_evaluate() -> None:
    alarm = evaluate([1] * 50, [1] * 50)

    assert alarm.verdict in set(AlarmVerdict)
    assert alarm.fired is False


def test_cli_exits_two_on_an_unhashable_outcome(tmp_path: Path) -> None:
    doc = tmp_path / "window.json"
    doc.write_text(
        json.dumps({"baseline": [1, 1, 1], "window": [1, {"pass": 0}]}), encoding="utf-8"
    )

    result = runner.invoke(app, ["assure-alarm", "check", "--window", str(doc)])

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 2, result.output
