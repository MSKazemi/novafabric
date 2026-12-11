"""``nova capture``: the working directory it records and the status it exits with."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell and signals")


def _manifest(capsule_dir: Path) -> dict:  # type: ignore[type-arg]
    return yaml.safe_load((capsule_dir / "capsule.yaml").read_text(encoding="utf-8"))


@posix
def test_workload_that_removes_its_working_directory_still_gets_a_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = tmp_path / "build"
    gone.mkdir()
    monkeypatch.chdir(gone)

    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        ["sh", "-c", 'echo done; rmdir "$PWD"'], timeout_s=30
    )

    assert result.exit_code == 0
    manifest = _manifest(result.capsule_dir)
    assert manifest["status"] == "success"
    assert manifest["working_directory"].endswith("/build")
    assert (result.capsule_dir / "redaction-proof.json").is_file()


@pytest.mark.parametrize(
    ("home", "cwd", "recorded"),
    [
        ("bob", "bob", "~"),
        ("bob", "bob/project", "~/project"),
        ("bob", "bobby/project", None),  # a sibling that shares the prefix
        ("/", "work", None),  # a container user whose HOME is the root
    ],
)
def test_home_is_abbreviated_only_as_whole_path_components(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    home: str,
    cwd: str,
    recorded: str | None,
) -> None:
    work = tmp_path / cwd
    work.mkdir(parents=True)
    monkeypatch.chdir(work)
    monkeypatch.setenv("HOME", home if home == "/" else str(tmp_path / home))

    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        [sys.executable, "-c", "pass"], timeout_s=30
    )

    assert _manifest(result.capsule_dir)["working_directory"] == (recorded or str(work))


@posix
def test_signal_killed_workload_exits_128_plus_signal(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        app,
        ["capture", "-o", str(tmp_path / "runs"), "--timeout", "30", "--",
         "sh", "-c", "kill -KILL $$"],
    )

    assert result.exit_code == 137, result.output
    (capsule_dir,) = (tmp_path / "runs").iterdir()
    # The capsule keeps the signal apart from a program that exited 137.
    assert _manifest(capsule_dir)["exit_code"] == -9
