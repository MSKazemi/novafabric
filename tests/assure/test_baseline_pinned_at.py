"""``pinned_at`` is an RFC 3339 timestamp, as the CLI and docs promise (ADR-0147 D1).

``nova assure-baseline pin --pinned-at`` is documented as "RFC 3339 timestamp",
but any string was written into the immutable pin: ``--pinned-at banana`` exited
0. The check runs when a pin is built (``pin_baseline`` / ``supersede``), never
when a stored pin is read back, so an old pin stays readable (A26).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.assure.baseline import (
    BaselineError,
    BaselinePin,
    BaselineRun,
    facet_from_capsule,
    pin_baseline,
    supersede,
)
from novafabric.cli.main import app

_ROOT = "sha256:" + "a" * 64
_RUNS = [BaselineRun(run_id="run-8f2a", baseline_root=_ROOT)]

runner = CliRunner()


@pytest.mark.parametrize(
    "value",
    [
        "2026-07-01T00:00:00Z",
        "2026-07-01T00:00:00z",
        "2026-07-01T02:00:00+02:00",
        "2026-07-01T00:00:00.123456Z",
        "2026-07-01 00:00:00+00:00",
    ],
)
def test_rfc3339_timestamps_are_accepted_and_kept_verbatim(value: str) -> None:
    pin = pin_baseline("bl", _RUNS, "goal", pinned_at=value)
    assert pin.pinned_at == value


@pytest.mark.parametrize(
    "value",
    [
        "banana",
        "",
        "   ",
        "2026-07-01",
        "2026-07-01T00:00:00",
        "07/01/2026",
        "2026-13-01T00:00:00Z",
    ],
)
def test_non_timestamps_are_refused(value: str) -> None:
    with pytest.raises(BaselineError, match="pinned_at"):
        pin_baseline("bl", _RUNS, "goal", pinned_at=value)


def test_supersede_checks_pinned_at_too() -> None:
    previous = pin_baseline("bl", _RUNS, "goal", pinned_at="2026-07-01T00:00:00Z")
    with pytest.raises(BaselineError, match="pinned_at"):
        supersede(previous, _RUNS, pinned_at="next tuesday")


def test_a_stored_pin_with_a_free_form_pinned_at_stays_readable() -> None:
    """A26: never make stored evidence unreadable; only new pins are checked."""
    doc = {
        "baseline_id": "bl-old",
        "runs": [{"run_id": "run-8f2a", "baseline_root": _ROOT}],
        "criterion": "goal",
        "pinned_at": "banana",
    }
    pin = facet_from_capsule({"facets": {"baseline": doc}})
    assert pin is not None
    assert pin.pinned_at == "banana"
    assert BaselinePin.model_validate(doc).pinned_at == "banana"


def test_the_refusal_does_not_echo_a_long_value() -> None:
    long_value = "x" * 500
    with pytest.raises(BaselineError) as excinfo:
        pin_baseline("bl", _RUNS, "goal", pinned_at=long_value)
    assert long_value not in str(excinfo.value)


def test_cli_pin_exits_two_on_a_non_timestamp(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: run-8f2a\n", encoding="utf-8")
    out = tmp_path / "pin.json"
    result = runner.invoke(
        app,
        [
            "assure-baseline",
            "pin",
            "--capsule",
            str(capsule),
            "--run",
            "run-8f2a",
            "--id",
            "bl",
            "--criterion",
            "goal",
            "--pinned-at",
            "banana",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert not out.exists()


def test_pin_out_warns_only_when_it_overwrites(tmp_path: Path) -> None:
    capsule = tmp_path / "run-8f2a"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: run-8f2a\n")
    out = tmp_path / "pin.json"
    args = [
        "assure-baseline", "pin", "--capsule", str(capsule), "--run", "run-8f2a",
        "--id", "bl", "--criterion", "goal",
        "--pinned-at", "2026-07-01T00:00:00Z", "--out", str(out),
    ]
    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.output
    assert "overwriting" not in first.stderr
    second = runner.invoke(app, args)
    assert second.exit_code == 0, second.output
    assert "overwriting existing file" in second.stderr
