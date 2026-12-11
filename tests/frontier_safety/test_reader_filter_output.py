"""``nova safety`` readers: a filtered-out record is not "nothing recorded"."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from rich.console import Console
from typer.testing import CliRunner

import novafabric.cli.frontier_safety as cli_mod
from novafabric.cli.main import app
from novafabric.frontier_safety import (
    ControlDecision,
    ElicitationRecord,
    TripwireTrigger,
    attach_facet,
    build_facet,
    digest_ref,
)

runner = CliRunner()


@pytest.fixture(autouse=True)
def _wide_console(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_mod, "console", Console(width=200))


def _capsule(root: Path, indicator: str = "asl-4.autonomy") -> Path:
    facet = build_facet(
        control_decisions=[
            ControlDecision(
                protocol="resample",
                decision="defer",
                governed_action_ref=digest_ref("a"),
                monitor_ref=digest_ref("m"),
                verdict_ref=digest_ref("l"),
            )
        ],
        tripwire_triggers=[
            TripwireTrigger(
                indicator_id=indicator,
                framework="anthropic_rsp",
                commitment_ref=digest_ref("c"),
                triggered_by_ref=digest_ref("t"),
            )
        ],
        elicitation_records=[
            ElicitationRecord(
                elicitation_effort="typical", elicitation_ref=digest_ref("e")
            )
        ],
    )
    manifest = attach_facet({"run_id": "run-01"}, facet)
    capsule_dir = root / "run-01"
    capsule_dir.mkdir()
    (capsule_dir / "capsule.yaml").write_text(
        yaml.safe_dump(json.loads(json.dumps(manifest))), encoding="utf-8"
    )
    return capsule_dir


@pytest.mark.parametrize(
    ("argv", "expected", "absent"),
    [
        (
            ["control", "show", "--action", digest_ref("other")],
            "No control-protocol decision matches --action (1 recorded",
            "decisions recorded",
        ),
        (
            ["tripwire", "list", "--framework", "deepmind_fsf"],
            "No tripwire trigger matches --framework (1 fired",
            "No tripwire triggers recorded",
        ),
        (
            ["signal", "list", "--type", "deception"],
            "No signal matches --type (1 alignment-risk record(s)",
            "No alignment-risk signals recorded",
        ),
    ],
)
def test_filtered_out_is_not_nothing_recorded(
    tmp_path: Path, argv: list[str], expected: str, absent: str
) -> None:
    result = runner.invoke(app, ["safety", *argv, "--capsule", str(_capsule(tmp_path))])
    output = " ".join(result.output.split())
    assert result.exit_code == 0, result.output
    assert expected in output
    assert absent not in output


@pytest.mark.parametrize("indicator", ["ccl[cyber]", "ccl[/x]"])
def test_indicator_with_brackets_is_printed_as_written(tmp_path: Path, indicator: str) -> None:
    capsule_dir = _capsule(tmp_path, indicator)
    result = runner.invoke(app, ["safety", "tripwire", "list", "--capsule", str(capsule_dir)])
    assert result.exit_code == 0, result.output
    assert indicator in result.output


def test_non_utf8_manifest_exits_2(tmp_path: Path) -> None:
    capsule_dir = _capsule(tmp_path)
    (capsule_dir / "capsule.yaml").write_bytes(b"\xff\xfe\x00")
    result = runner.invoke(app, ["safety", "control", "show", "--capsule", str(capsule_dir)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
