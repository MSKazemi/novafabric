"""A capsule whose empty ``inputs/`` was dropped in transit still validates.

git, zip tools, object stores and backup sets carry files only, so an empty
``inputs/`` (the common case: most runs read no input artifact) never survives the
trip, and ``nova validate`` used to fail the copy with ``missing directory: inputs``.

Acceptance criteria:

* ``inputs/`` or ``outputs/`` absent → valid (absent means empty).
* A capsule committed to git and cloned → valid.
* A regular file or a symlink (dangling or to a real directory) at ``inputs`` → an error.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture()
def capsule_dir(tmp_path: Path) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    return orch.run(command=[sys.executable, "-c", "pass"]).capsule_dir


def _validate(path: Path) -> tuple[int, str]:
    result = runner.invoke(app, ["validate", str(path)])
    return result.exit_code, result.output


def test_a_fresh_capsule_has_an_empty_inputs_dir(capsule_dir: Path) -> None:
    """The case this file is about: nothing in inputs/, so nothing carries it."""
    assert (capsule_dir / "inputs").is_dir()
    assert not any((capsule_dir / "inputs").iterdir())


@pytest.mark.parametrize("dname", ["inputs", "outputs"])
def test_an_absent_dir_is_an_empty_one(capsule_dir: Path, dname: str) -> None:
    shutil.rmtree(capsule_dir / dname)
    code, out = _validate(capsule_dir)
    assert code == 0, out
    assert "missing directory" not in out


def test_a_capsule_cloned_from_git_validates(capsule_dir: Path, tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }

    # The local clone below copies the object directory: nothing may change it in the background.
    quiet = ("-c", "maintenance.auto=false", "-c", "gc.auto=0")

    def git(*args: str, cwd: Path) -> None:
        subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *quiet, *args],
            cwd=cwd, env=env, check=True, capture_output=True, timeout=60,
        )

    repo = tmp_path / "repo"
    shutil.copytree(capsule_dir, repo / "capsule")
    git("init", "-q", cwd=repo)
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "capsule", cwd=repo)
    clone = tmp_path / "clone"
    git("clone", "-q", str(repo), str(clone), cwd=tmp_path)
    assert not (clone / "capsule" / "inputs").exists(), "git kept an empty directory?"
    code, out = _validate(clone / "capsule")
    assert code == 0, out


def test_a_file_where_inputs_belongs_is_still_an_error(capsule_dir: Path) -> None:
    shutil.rmtree(capsule_dir / "inputs")
    (capsule_dir / "inputs").write_text("not a directory\n")
    code, out = _validate(capsule_dir)
    assert code == 1, out
    assert "not a directory: inputs" in out


def test_a_dangling_symlink_where_inputs_belongs_is_an_error(
    capsule_dir: Path, tmp_path: Path
) -> None:
    shutil.rmtree(capsule_dir / "inputs")
    (capsule_dir / "inputs").symlink_to(tmp_path / "nowhere")
    code, out = _validate(capsule_dir)
    assert code == 1, out


def test_a_symlink_to_a_real_directory_is_an_error(capsule_dir: Path, tmp_path: Path) -> None:
    """Capsule readers never follow a link; validate must not accept one as inputs/."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    shutil.rmtree(capsule_dir / "inputs")
    (capsule_dir / "inputs").symlink_to(elsewhere, target_is_directory=True)
    code, out = _validate(capsule_dir)
    assert code == 1, out
    assert "not a directory: inputs" in out
