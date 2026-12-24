"""``nova eval inter-rater`` CLI smoke (ADR-0154 D4 / NF-224, experimental)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from _help_assert import assert_flag_in_help
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.eval.integrity.inter_rater import HONESTY_LINE

runner = CliRunner()

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "inter-rater"


def _capsule(tmp_path: Path, fixture: str) -> Path:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    shutil.copy(FIXTURES / fixture / "scores.jsonl", capsule / "scores.jsonl")
    return capsule


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_text_report(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "valid")
    result = runner.invoke(app, ["eval", "inter-rater", "--capsule", str(capsule)])
    assert result.exit_code == 0, result.output
    out = _flat(result.output)
    assert "Human scores: 19 (other sources ignored: 1, superseded: 1)" in out
    assert "helpful: alpha=0.643 tier=unreliable metric=nominal raters=3 items=4" in out
    assert "quality: alpha=0.878 tier=reliable metric=interval raters=2 items=3" in out
    assert "tone: alpha=n/a tier=n/a" in out
    assert "no item was scored by two or more raters" in out
    assert _flat(HONESTY_LINE) in out
    assert "alice@example.org" not in result.output


def test_imported_scores_are_named_here_and_in_the_score_list(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "valid")
    log = capsule / "scores.jsonl"
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    first = next(line for line in lines if line["source"] == "human")
    first["external_ref"] = "langfuse:s1"
    log.write_text("".join(json.dumps(line) + "\n" for line in lines))

    report = runner.invoke(app, ["eval", "inter-rater", "--capsule", str(capsule)])
    assert report.exit_code == 0, report.output
    assert (
        "1 human score(s) were imported from another tool; nothing shows that a person gave them"
        in _flat(report.output)
    )
    listed = runner.invoke(app, ["eval", "score", "list", "--capsule", str(capsule)])
    assert listed.exit_code == 0, listed.output
    assert listed.output.count("(imported)") == 1


def test_json_report(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "valid")
    result = runner.invoke(
        app, ["eval", "inter-rater", "--capsule", str(capsule), "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["coefficient"] == "krippendorff_alpha"
    assert payload["honesty_line"] == HONESTY_LINE
    names = [c["name"] for c in payload["criteria"]]
    assert names == ["helpful", "quality", "tone"]
    quality = payload["criteria"][1]
    assert quality["reliability_tier"] == "reliable"
    assert quality["value"] == pytest.approx(1 - 10 / 82)
    assert all(ref.startswith("sha256:") for ref in quality["rater_refs"])
    assert "bob@example.org" not in result.output


def test_name_filter(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "valid")
    result = runner.invoke(
        app,
        ["eval", "inter-rater", "--capsule", str(capsule), "--name", "quality", "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert [c["name"] for c in payload["criteria"]] == ["quality"]


def test_unknown_name_exits_2(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "valid")
    result = runner.invoke(
        app, ["eval", "inter-rater", "--capsule", str(capsule), "--name", "absent"]
    )
    assert result.exit_code == 2
    assert "no human scores for criterion 'absent'" in result.output


def test_invalid_scores_log_exits_2(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "invalid")
    result = runner.invoke(app, ["eval", "inter-rater", "--capsule", str(capsule)])
    assert result.exit_code == 2
    assert "could not read scores.jsonl" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


def test_missing_capsule_exits_2(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["eval", "inter-rater", "--capsule", str(tmp_path / "nope")]
    )
    assert result.exit_code == 2
    assert "capsule directory not found" in result.output


def test_capsule_without_scores_reports_nothing_measured(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    result = runner.invoke(app, ["eval", "inter-rater", "--capsule", str(capsule)])
    assert result.exit_code == 0, result.output
    assert "No human scores in this capsule." in result.output
    assert "alpha=" not in result.output


def test_scores_log_through_a_symlink_is_refused(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "scores.jsonl").symlink_to(FIXTURES / "valid" / "scores.jsonl")
    result = runner.invoke(app, ["eval", "inter-rater", "--capsule", str(capsule)])
    assert result.exit_code == 2
    assert "could not read scores.jsonl" in result.output


def test_help_renders() -> None:
    result = runner.invoke(app, ["eval", "inter-rater", "--help"])
    assert result.exit_code == 0
    assert_flag_in_help(result, "--capsule")
