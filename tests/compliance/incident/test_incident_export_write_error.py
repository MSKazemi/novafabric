"""``nova incident export``: an unwritable --output exits cleanly and does not transition.

``path.write_text`` used to raise straight out of the command, so a missing
parent directory or a directory at ``--output`` printed a traceback.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.incident import incident_app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    monkeypatch.delenv("NOVAFABRIC_INCIDENTS_DB_PATH", raising=False)
    monkeypatch.chdir(tmp_path)


def _open_incident() -> str:
    result = runner.invoke(
        incident_app,
        [
            "open",
            "--title", "Tool misuse",
            "--classification", "unauthorized_tool_use",
            "--severity", "high",
            "--occurred-at", "2026-06-10T08:00:00+00:00",
        ],
    )
    assert result.exit_code == 0, result.output
    return result.output.split()[2]


def _status_line(incident_id: str) -> str:
    result = runner.invoke(incident_app, ["status", incident_id])
    assert result.exit_code == 0, result.output
    return next(line for line in result.output.splitlines() if line.startswith("status:"))


@pytest.mark.parametrize("fmt", ["aim", "nis2", "dora"])
def test_missing_parent_dir_is_a_clean_error(tmp_path: Path, fmt: str) -> None:
    inc = _open_incident()
    target = tmp_path / "no-such-dir" / "report.json"
    result = runner.invoke(
        incident_app, ["export", inc, "--format", fmt, "--output", str(target)]
    )
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "cannot write" in result.output
    assert "Traceback" not in result.output
    assert not target.exists()
    # Nothing was reported, so the incident stays open.
    assert _status_line(inc).split()[-1] == "open"


def test_directory_at_output_is_a_clean_error(tmp_path: Path) -> None:
    inc = _open_incident()
    target = tmp_path / "a-directory"
    target.mkdir()
    result = runner.invoke(incident_app, ["export", inc, "--output", str(target)])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "cannot write" in result.output
    assert _status_line(inc).split()[-1] == "open"


def test_writable_output_still_exports_and_transitions(tmp_path: Path) -> None:
    inc = _open_incident()
    target = tmp_path / "report.json"
    result = runner.invoke(incident_app, ["export", inc, "--output", str(target)])
    assert result.exit_code == 0, result.output
    assert target.is_file()
    assert _status_line(inc).split()[-1] == "reported"
