"""``nova audit-log export`` says when there is no log, and fails when there had to be one.

A deleted ``audit.jsonl`` exported as ``0 entries`` with exit 0 and no word about it.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.chdir(tmp_path)  # holds are also looked for under the working directory


def _export(*args: str) -> Result:
    return CliRunner().invoke(app, ["audit-log", "export", *args])


def _said(result: Result) -> str:
    return " ".join(result.output.split())


def _record(tmp_path: Path, relative: str, text: str = "{}\n") -> None:
    path = tmp_path / "home" / relative
    path.parent.mkdir(parents=True)
    path.write_text(text)


def _bypass(**signed: str) -> str:
    """A stored bypass envelope; only its payload is read."""
    payload = {"valid_until": "2026-01-01T00:00:00+00:00", **signed}
    return json.dumps({"payload": base64.b64encode(json.dumps(payload).encode()).decode()})


_DATED = _bypass(issued_at="2026-01-01T00:00:00+00:00")


def test_a_new_installation_exits_0_and_says_there_is_no_log() -> None:
    result = _export()
    assert result.exit_code == 0, result.output
    assert "no audit log at" in _said(result)


@pytest.mark.parametrize(
    ("relative", "text", "named"),
    [
        ("promote/cap-1/bypass/b-1.json", _DATED, "a stored seal bypass"),
        ("registries/reg/holds.jsonl", "{}\n", "a legal hold"),
    ],
)
def test_a_missing_log_that_had_to_exist_exits_3(
    tmp_path: Path, relative: str, text: str, named: str
) -> None:
    _record(tmp_path, relative, text)
    result = _export()
    assert result.exit_code == 3, result.output
    assert named in _said(result)


@pytest.mark.parametrize("text", [_bypass(), "not json", "[]", "{}"])
def test_a_bypass_that_does_not_show_an_audit_entry_exits_0(tmp_path: Path, text: str) -> None:
    """Releases before v0.107.0 did not audit a bypass and signed no ``issued_at``."""
    _record(tmp_path, "promote/cap-1/bypass/b-1.json", text)
    result = _export()
    assert result.exit_code == 0, result.output
    assert "no audit log at" in _said(result)


def test_an_empty_hold_ledger_is_no_record(tmp_path: Path) -> None:
    _record(tmp_path, "registries/reg/holds.jsonl", "")
    assert _export().exit_code == 0


def test_an_empty_log_is_not_a_missing_one(tmp_path: Path) -> None:
    _record(tmp_path, "promote/cap-1/bypass/b-1.json", _DATED)
    (tmp_path / "audit.jsonl").write_text("")
    result = _export()
    assert result.exit_code == 0, result.output
    assert "no audit log" not in _said(result)


def test_a_missing_dashboard_log_is_said_and_exits_0(tmp_path: Path) -> None:
    _record(tmp_path, "registries/reg/holds.jsonl")
    result = _export("--source", "dashboard")
    assert result.exit_code == 0, result.output
    assert "no dashboard audit log at" in _said(result)
