"""``make verify-smoke`` fails when ``nova verify`` fails."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(shutil.which("make") is None, reason="needs make")


def _smoke(tmp_path: Path, verify_rc: int) -> subprocess.CompletedProcess[str]:
    """Run the target with a ``uv`` stub whose exit code stands for ``nova verify``."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(f'#!/bin/sh\necho "uv $*"\nexit {verify_rc}\n')
    uv.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "NOVAFABRIC_HOME": str(tmp_path / "nf"),
    }
    return subprocess.run(
        ["make", "-s", "-C", str(REPO), "verify-smoke"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _capsule(tmp_path: Path, name: str, *, sealed: bool) -> Path:
    capsule = tmp_path / "nf" / "capsules" / name
    capsule.mkdir(parents=True)
    if sealed:
        (capsule / ".seal").mkdir()
    return capsule


@pytest.mark.parametrize("verify_rc", [0, 1])
def test_sealed_capsule_reports_the_verification_result(
    tmp_path: Path, verify_rc: int
) -> None:
    capsule = _capsule(tmp_path, "run-1", sealed=True)
    result = _smoke(tmp_path, verify_rc)
    assert f"uv run nova verify {capsule}" in result.stdout
    assert (result.returncode == 0) is (verify_rc == 0)


def test_unsealed_capsule_is_skipped_and_says_so(tmp_path: Path) -> None:
    _capsule(tmp_path, "run-1", sealed=False)
    result = _smoke(tmp_path, 1)
    assert result.returncode == 0, result.stderr
    assert "not sealed" in result.stdout
    assert "uv run" not in result.stdout


def test_a_stray_file_is_not_taken_for_the_newest_capsule(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "run-1", sealed=True)
    stray = capsule.parent / "index.db"
    stray.write_text("")
    os.utime(capsule, (1, 1))
    result = _smoke(tmp_path, 0)
    assert f"uv run nova verify {capsule}" in result.stdout


def test_no_capsules_is_not_a_failure(tmp_path: Path) -> None:
    result = _smoke(tmp_path, 1)
    assert result.returncode == 0, result.stderr
    assert "No capsules found" in result.stdout
