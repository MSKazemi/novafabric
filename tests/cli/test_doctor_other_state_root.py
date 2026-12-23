"""``nova doctor`` names seal bundles kept only in an older state location.

With ``NOVAFABRIC_HOME`` unset the seal commands, the server and the dashboard write under the
XDG data directory and still read what earlier releases left under ``~/.novafabric``. The doctor
lists a capsule with a bundle that is only there, and names the command that copies it. It
reads no bundle, moves no file and creates no directory.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

PROPOSAL = {"capsule_id": "cap-aaa", "state": "proposed"}


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("NOVAFABRIC_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)


def _proposal(root: Path, capsule: str) -> Path:
    path = root / "promote" / capsule / "proposal" / "p.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(PROPOSAL))
    return path


def _doctor() -> str:
    result = runner.invoke(app, ["doctor"])
    assert "Traceback" not in result.output, result.output
    return result.output


def test_a_proposal_only_in_the_other_location_is_named_with_the_command(tmp_path: Path) -> None:
    other = tmp_path / ".novafabric"  # nova_home() with NOVAFABRIC_HOME unset
    proposal = _proposal(other, "cap-aaa")

    output = _doctor()

    assert "another state location" in output
    assert "cap-aaa" in output
    assert "nova seal migrate-bundles" in output
    assert proposal.read_text() == json.dumps(PROPOSAL)  # read-only: nothing moved


def test_nothing_is_created_by_the_check(tmp_path: Path) -> None:
    _proposal(tmp_path / ".novafabric", "cap-aaa")
    _doctor()

    assert not (tmp_path / ".local" / "share" / "novafabric").exists()
    assert not (tmp_path / ".local" / "share" / "novafabric" / "promote").exists()


def test_a_proposal_in_the_current_location_is_not_reported(tmp_path: Path) -> None:
    current = tmp_path / ".local" / "share" / "novafabric"  # seal_data_dir() here
    _proposal(current, "cap-bbb")

    assert "another state location" not in _doctor()


def test_with_nova_home_set_there_is_no_second_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / ".nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    _proposal(tmp_path / ".novafabric", "cap-aaa")  # stale, but not a second root now

    assert "another state location" not in _doctor()


def test_a_store_with_no_proposal_file_is_not_reported(tmp_path: Path) -> None:
    (tmp_path / ".novafabric" / "promote" / "cap-ccc" / "proposal").mkdir(parents=True)
    (tmp_path / ".novafabric" / "promote" / "cap-ccc" / "proposal" / "notes.txt").write_text("x")

    assert "another state location" not in _doctor()


@pytest.mark.parametrize("kind", ["approval", "bypass"])
def test_an_approval_or_a_bypass_is_reported_too(tmp_path: Path, kind: str) -> None:
    # The dashboard wrote bypasses, never proposals.
    path = tmp_path / ".novafabric" / "promote" / "cap-ddd" / kind / "x.json"
    path.parent.mkdir(parents=True)
    path.write_text("{}")

    assert "cap-ddd" in _doctor()


def test_a_bundle_already_copied_is_not_reported(tmp_path: Path) -> None:
    _proposal(tmp_path / ".novafabric", "cap-aaa")
    _proposal(tmp_path / ".local" / "share" / "novafabric", "cap-aaa")

    assert "another state location" not in _doctor()
