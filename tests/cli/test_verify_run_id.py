"""``nova verify`` takes the run id ``nova capture`` prints, as validate and replay do."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One sealed capsule in the default store, seen from an empty directory."""
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    result = runner.invoke(app, ["seal", "init"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["capture", sys.executable, "-c", "print('hi')"])
    assert result.exit_code == 0, result.output
    return next((home / "capsules").iterdir())


def test_a_run_id_is_verified_and_the_copy_is_named(capsule: Path) -> None:
    result = runner.invoke(app, ["verify", capsule.name])
    assert result.exit_code == 0, result.output
    assert "signature_ok=True" in result.output
    assert f"verifying {capsule}" in result.output


def test_a_changed_capsule_still_fails_by_run_id(capsule: Path) -> None:
    (capsule / "outputs" / "stdout.txt").write_text("changed")
    result = runner.invoke(app, ["verify", capsule.name])
    assert result.exit_code == 1


def test_a_directory_here_wins_over_the_store(capsule: Path) -> None:
    Path(capsule.name).mkdir()  # an unpacked archive that lost its files
    result = runner.invoke(app, ["verify", capsule.name])
    assert "signature_ok=True" not in result.output
    assert "verifying" not in result.output


def test_a_dangling_link_is_not_looked_up(capsule: Path) -> None:
    Path(capsule.name).symlink_to("gone")
    result = runner.invoke(app, ["verify", capsule.name])
    assert result.exit_code == 1
    assert "capsule directory not found" in result.output


def test_an_unknown_id_says_where_it_looked(capsule: Path) -> None:
    result = runner.invoke(app, ["verify", "01NOSUCHRUN"])
    assert result.exit_code == 1
    assert str(capsule.parent) in result.output
    result = runner.invoke(app, ["verify", "01NOSUCHRUN", "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["valid"] is False


def test_the_json_report_names_the_copy_that_was_read(capsule: Path) -> None:
    result = runner.invoke(app, ["verify", capsule.name, "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["valid"] is True
    assert report["capsule"] == capsule.name
    assert report["capsule_path"] == str(capsule.resolve())


@pytest.mark.parametrize("command", [["verify"], ["verify", "--json"], ["validate"], ["replay"]])
@pytest.mark.parametrize("typed", ["./{}", "{}/"])
def test_a_path_that_does_not_exist_is_never_a_run_id(
    capsule: Path, command: list[str], typed: str
) -> None:
    """An archive that failed to unpack here must not pass as the copy in the store."""
    result = runner.invoke(app, [*command, typed.format(capsule.name)])
    assert result.exit_code == 1, result.output
    assert str(capsule) not in result.output


@pytest.mark.parametrize("command", [["validate"], ["replay", "--dry-run"]])
def test_validate_and_replay_still_take_the_plain_run_id(
    capsule: Path, command: list[str]
) -> None:
    result = runner.invoke(app, [*command, capsule.name])
    assert result.exit_code == 0, result.output
