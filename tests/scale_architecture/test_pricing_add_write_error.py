"""`nova pricing add` reports a catalog it cannot write as an error, not a traceback."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.pricing import app as pricing_app

runner = CliRunner()


def _all_output(result: Any) -> str:
    """stdout + stderr (click >= 8.2 no longer mixes them into .output)."""
    try:
        stderr = result.stderr or ""
    except ValueError:  # stderr not captured separately
        stderr = ""
    return result.output + stderr


@pytest.fixture(autouse=True)
def _isolated_layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    xdg = tmp_path / "xdg"
    project = tmp_path / "project"
    for directory in (home, xdg, project):
        directory.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.chdir(project)
    return tmp_path


def _add(*extra: str) -> Any:
    return runner.invoke(
        pricing_app, ["add", "local-model", "--input", "0.1", "--output", "0.3", *extra]
    )


def test_parent_is_a_file_fails_cleanly(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    target = blocker / "pricing.yaml"
    result = _add("--catalog", str(target))
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    out = _all_output(result)
    assert "Pricing error: cannot write catalog" in out
    assert "added pricing" not in out
    assert blocker.read_text() == "x"


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root ignores directory write permission",
)
def test_read_only_directory_fails_cleanly(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        result = _add("--catalog", str(locked / "pricing.yaml"))
    finally:
        locked.chmod(stat.S_IRWXU)
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert "cannot write catalog" in _all_output(result)
    assert not (locked / "pricing.yaml").exists()


def test_unsupported_suffix_creates_no_directory(tmp_path: Path) -> None:
    target = tmp_path / "new-dir" / "pricing.toml"
    result = _add("--catalog", str(target))
    assert result.exit_code == 1
    assert "unsupported catalog suffix" in _all_output(result)
    assert not target.parent.exists()


def test_writable_catalog_is_still_written(tmp_path: Path) -> None:
    target = tmp_path / "fresh" / "pricing.yaml"
    result = _add("--catalog", str(target))
    assert result.exit_code == 0, _all_output(result)
    document = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert document["models"][0]["model_id"] == "local-model"
