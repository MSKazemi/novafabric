"""A selector that fails must fail the scoped run, never pass it as "nothing to run".

`scripts/run-scoped-tests.sh` used to ignore the selector's exit status. A crash in
`scripts/testsel.py` (a corrupt index, a git error) printed nothing on stdout, the
runner read the empty selection as "nothing to run" and exited 0, and the Stop hook
reported the turn green. The selector's stderr also went to a fixed
`/tmp/testsel.err` shared by every concurrent session, so one run could print
another run's reason.

`changed_files` had the same blind spot one level down: a failed `git status` /
`git diff` produced empty output, which read as "no changed files".
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import shutil
import stat
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
RUNNER = REPO / "scripts" / "run-scoped-tests.sh"
SELECTOR = REPO / "scripts" / "testsel.py"


@pytest.fixture(scope="module")
def testsel():
    spec = importlib.util.spec_from_file_location("_testsel_failure", SELECTOR)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _executable(path: pathlib.Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _run_runner(
    tmp_path: pathlib.Path, selector_body: str
) -> tuple[subprocess.CompletedProcess[str], pathlib.Path]:
    """Run a copy of the runner whose `.venv/bin/python` is *selector_body*."""
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True)
    shutil.copy2(RUNNER, tree / "scripts" / "run-scoped-tests.sh")
    _executable(tree / ".venv" / "bin" / "python", selector_body)
    # Never reached in these cases; present so a regression fails loudly, not by running pytest.
    _executable(tree / "scripts" / "test-pool.sh", "#!/bin/sh\necho 'test-pool reached'\nexit 99\n")
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "TMPDIR": str(tmpdir),
        "PYTEST_XDIST_AUTO_NUM_WORKERS": "1",
    }
    result = subprocess.run(
        ["bash", str(tree / "scripts" / "run-scoped-tests.sh"), "direct"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    return result, tmpdir


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_failing_selector_fails_the_run(tmp_path: pathlib.Path) -> None:
    result, tmpdir = _run_runner(tmp_path, "#!/bin/sh\necho 'index is corrupt' >&2\nexit 3\n")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "selector failed (exit 3)" in result.stdout
    assert "index is corrupt" in result.stdout
    assert "nothing to run" not in result.stdout
    assert "test-pool reached" not in result.stdout
    assert list(tmpdir.iterdir()) == [], "the per-run temp file must be removed"


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_an_empty_selection_from_a_healthy_selector_still_passes(tmp_path: pathlib.Path) -> None:
    result, tmpdir = _run_runner(tmp_path, "#!/bin/sh\necho 'no changed files' >&2\nexit 0\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "nothing to run — no changed files" in result.stdout
    assert list(tmpdir.iterdir()) == []


def test_the_runner_no_longer_writes_a_shared_fixed_temp_file() -> None:
    assert "/tmp/testsel.err" not in RUNNER.read_text()


def test_changed_files_refuses_a_failed_git_command(testsel, monkeypatch) -> None:
    def failed(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 128, "", "fatal: not a git repository")

    monkeypatch.setattr(testsel.subprocess, "run", failed)
    with pytest.raises(testsel.ChangedFilesError, match="not a git repository"):
        testsel.changed_files()
    with pytest.raises(testsel.ChangedFilesError, match="exited 128"):
        testsel.changed_files("no-such-ref")


def test_changed_files_still_parses_a_successful_status(testsel, monkeypatch) -> None:
    def ok(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 0, " M src/novafabric/x.py\n", "")

    monkeypatch.setattr(testsel.subprocess, "run", ok)
    assert testsel.changed_files() == ["src/novafabric/x.py"]


def test_main_exits_non_zero_when_git_cannot_list_changes(
    testsel, monkeypatch, tmp_path: pathlib.Path, capsys
) -> None:
    # An existing (empty) index under a temp REPO: main must not write into the real tree.
    (tmp_path / ".testsel-index.json").write_text("{}")
    monkeypatch.setattr(testsel, "REPO", tmp_path)

    def broken(_base=None):
        raise testsel.ChangedFilesError("`git status --porcelain` exited 128: fatal")

    monkeypatch.setattr(testsel, "changed_files", broken)
    monkeypatch.setattr(sys, "argv", ["testsel.py", "--mode", "direct"])
    assert testsel.main() == 2
    captured = capsys.readouterr()
    assert captured.out == "", "a failed selector must print no selection"
    assert "cannot list the changed files" in captured.err
