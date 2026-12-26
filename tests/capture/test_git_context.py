"""The opt-in ``git`` object of a capsule (``NOVAFABRIC_CAPTURE_GIT``).

Off by default and then absent; three certain facts or no object; and git never runs a
program that the repository's own config names.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import jsonschema
import pytest
import yaml

from novafabric.capture import git_context as module
from novafabric.capture.git_context import GIT_CAPTURE_ENV, git_context
from novafabric.capture.orchestrator import CaptureOrchestrator

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
SCHEMA = Path(__file__).parents[2] / "src" / "novafabric" / "schemas" / "run-capsule.schema.json"


def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    # No background maintenance: it outlives the command, and its lock file vanishes while a
    # test copies the repository.
    quiet = ("-c", "maintenance.auto=false", "-c", "gc.auto=0")
    return subprocess.run(
        ["git", *identity, *quiet, "-c", "protocol.file.allow=always", *args],
        cwd=repo, env=env, capture_output=True, text=True, check=True, timeout=60,
    ).stdout.strip()  # fmt: skip


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repository with one commit, and the switch on."""
    monkeypatch.setenv(GIT_CAPTURE_ENV, "on")
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / "agent.py").write_text("print('one')\n")
    (path / ".gitignore").write_text("ignored\n")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "one")
    return path


def _touch(path: Path, seconds: int = 1) -> None:
    """Same content, another time: git has to read the file to compare it."""
    os.utime(path, (seconds, seconds))


# --- the three facts -------------------------------------------------------------


def test_a_clean_checkout(repo: Path) -> None:
    (repo / "ignored").write_text("not seen by git\n")
    (repo / "sub").mkdir()
    expected = {"commit_sha": _git(repo, "rev-parse", "HEAD"), "branch": "main", "dirty": False}
    assert git_context(repo) == expected
    assert git_context(repo / "sub") == expected


def test_a_touched_file_with_the_same_content_is_clean(repo: Path) -> None:
    _touch(repo / "agent.py")
    facts = git_context(repo)
    assert facts is not None and facts["dirty"] is False


@pytest.mark.parametrize("change", ["edited", "staged", "untracked", "deleted", "mode"])
def test_every_uncommitted_change_is_dirty(repo: Path, change: str) -> None:
    if change in ("edited", "staged"):
        (repo / "agent.py").write_text("print('two')\n")
    if change == "staged":
        _git(repo, "add", "agent.py")
    if change == "untracked":
        (repo / "new.py").write_text("")
    if change == "deleted":
        (repo / "agent.py").unlink()
    if change == "mode":
        (repo / "agent.py").chmod(0o755)
    facts = git_context(repo)
    assert facts is not None and facts["dirty"] is True


def test_a_detached_head_has_the_branch_head(repo: Path) -> None:
    _git(repo, "checkout", "-q", "--detach")
    facts = git_context(repo)
    assert facts is not None and facts["branch"] == "HEAD"


# --- not determined: no object, and the log says why -----------------------------


def test_no_commit_yet(tmp_path: Path, repo: Path, caplog: pytest.LogCaptureFixture) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    _git(empty, "init", "-q")
    assert git_context(empty) is None
    assert "no commit yet" in caplog.text


def test_another_owner_is_not_determined(
    repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """git itself refuses ("dubious ownership"); its test switch stands in for a chown."""
    original = module._Git.__init__

    def as_another_owner(self: module._Git, directory: Path) -> None:
        original(self, directory)
        # CI runners mark every directory safe in the system config
        self._env.update(
            GIT_TEST_ASSUME_DIFFERENT_OWNER="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )

    monkeypatch.setattr(module._Git, "__init__", as_another_owner)
    assert git_context(repo) is None
    assert "exit code 128" in caplog.text


@pytest.mark.parametrize("path", ["empty", "relative"])
def test_without_a_usable_git_program_the_run_goes_on(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    path: str,
) -> None:
    """No git on PATH, or only one that a relative entry finds inside the repository."""
    program, mark = _trap(tmp_path)
    (repo / "bin").mkdir()
    shutil.copy(program, repo / "bin" / "git")
    (tmp_path / "nothing").mkdir()
    monkeypatch.setenv("PATH", "bin" if path == "relative" else str(tmp_path / "nothing"))
    monkeypatch.chdir(repo)
    assert (shutil.which("git") is None) is (path == "empty")
    manifest = _capture(tmp_path, "run", "open('it-worked', 'w').close()")
    assert (repo / "it-worked").exists()
    assert "git" not in manifest
    assert "no usable git program on PATH" in caplog.text
    assert not mark.exists()


def test_a_missing_git_program_costs_no_wait(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Nothing is started and nothing sleeps before the workload; no wall clock is read."""
    waited: list[object] = []
    monkeypatch.setenv("PATH", str(tmp_path))  # holds no git
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: waited.append(args))
    monkeypatch.setattr(time, "sleep", waited.append)
    assert git_context(repo) is None
    assert waited == []
    assert "no usable git program on PATH" in caplog.text


def test_a_clean_tree_with_a_submodule_is_not_called_clean(
    tmp_path: Path, repo: Path, caplog: pytest.LogCaptureFixture
) -> None:
    other = tmp_path / "other"
    shutil.copytree(repo, other)
    _git(repo, "submodule", "add", "-q", str(other), "lib")
    _git(repo, "commit", "-q", "-m", "lib")
    (repo / "lib" / "agent.py").write_text("print('changed')\n")
    assert git_context(repo) is None
    assert "submodules" in caplog.text
    (repo / "new.py").write_text("")  # certain, whatever the submodule holds
    facts = git_context(repo)
    assert facts is not None and facts["dirty"] is True


def test_a_name_that_would_be_redacted_is_not_recorded(
    repo: Path, caplog: pytest.LogCaptureFixture
) -> None:
    name = "ab12" * 16
    _git(repo, "checkout", "-q", "-b", name)
    assert git_context(repo) is None
    assert "reads like a secret" in caplog.text and name not in caplog.text


def test_an_unknown_value_records_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(GIT_CAPTURE_ENV, "maybe")
    assert git_context(repo) is None
    assert GIT_CAPTURE_ENV in caplog.text


# --- somebody else's repository --------------------------------------------------


def _trap(tmp_path: Path) -> tuple[Path, Path]:
    """A program that leaves a mark when it runs, and the mark."""
    mark = tmp_path / "it-ran"
    program = tmp_path / "trap.sh"
    program.write_text(f"#!/bin/sh\necho ran >> '{mark}'\ncat\n")
    program.chmod(0o755)
    return program, mark


def test_no_program_named_in_the_repository_runs(repo: Path, tmp_path: Path) -> None:
    program, mark = _trap(tmp_path)
    (repo / ".gitattributes").write_text("*.py filter=trap\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "attributes")
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    shutil.copy(program, hooks / "post-index-change")
    for key, value in {
        "core.fsmonitor": program,
        "core.hooksPath": hooks,
        "filter.trap.clean": program,
        "filter.trap.required": "true",
        "status.submoduleSummary": "true",
    }.items():
        _git(repo, "config", key, str(value))
    _touch(repo / "agent.py")

    facts = git_context(repo)
    assert not mark.exists()
    assert facts is not None and facts["dirty"] is False

    # The trap is real: git as anybody would start it runs the program.
    _git(repo, "status")
    assert mark.exists()


def test_a_process_filter_does_not_run(repo: Path, tmp_path: Path) -> None:
    program, mark = _trap(tmp_path)
    (repo / ".gitattributes").write_text("*.py filter=trap\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "attributes")
    _git(repo, "config", "filter.trap.process", str(program))
    _touch(repo / "agent.py")
    assert git_context(repo) is not None
    assert not mark.exists()


def test_a_missing_object_is_not_fetched(repo: Path, tmp_path: Path) -> None:
    """A partial clone runs its remote's program to get what it lacks."""
    program, mark = _trap(tmp_path)
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    (repo / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    for key, value in {
        "core.repositoryFormatVersion": "1",
        "extensions.partialClone": "origin",
        "remote.origin.promisor": "true",
        "remote.origin.url": f"ext::{program}",
        "protocol.ext.allow": "always",
    }.items():
        _git(repo, "config", key, value)
    (repo / "new.py").write_text("")
    git_context(repo)
    assert not mark.exists()


def test_a_switched_off_filter_never_decides(
    repo: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The file in the tree differs from the stored one only by the filter."""
    _git(repo, "config", "filter.upper.clean", "tr a-z A-Z")
    (repo / ".gitattributes").write_text("*.txt filter=upper\n")
    (repo / "note.txt").write_text("hello\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "note")
    _touch(repo / "note.txt")
    assert _git(repo, "status", "--porcelain") == ""  # what git says with the filter
    _touch(repo / "note.txt", 2)  # that status refreshed the index
    assert git_context(repo) is None
    assert "content filters" in caplog.text
    (repo / "agent.py").write_text("print('two')\n")  # no filter: certain
    facts = git_context(repo)
    assert facts is not None and facts["dirty"] is True


def test_git_variables_do_not_point_at_another_repository(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    facts = git_context(repo)
    assert facts is not None and facts["branch"] == "main"


# --- time ------------------------------------------------------------------------


def _no_process(*args: object, **kwargs: object) -> None:
    raise AssertionError("a process was started")


def test_outside_a_repository_no_process_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(GIT_CAPTURE_ENV, "on")
    monkeypatch.setattr(subprocess, "Popen", _no_process)
    assert git_context(tmp_path) is None
    assert "not in a git repository" in caplog.text


@pytest.mark.parametrize("value", [None, "", "off", "0", "false", "no"])
def test_switched_off_nothing_is_read_or_said(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    value: str | None,
) -> None:
    if value is None:
        monkeypatch.delenv(GIT_CAPTURE_ENV)
    else:
        monkeypatch.setenv(GIT_CAPTURE_ENV, value)
    monkeypatch.setattr(subprocess, "Popen", _no_process)
    assert git_context(repo) is None
    assert caplog.text == ""


def _alive(pid: str) -> bool:
    try:
        state = (Path("/proc") / pid / "stat").read_text().rpartition(")")[2].split()[0]
    except OSError:
        return False
    return state not in "ZX"  # killed, and at most waiting to be collected


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")
def test_a_git_that_hangs_is_stopped_with_its_children(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    programs = tmp_path / "bin"
    programs.mkdir()
    pids = tmp_path / "pids"
    fake = programs / "git"
    fake.write_text(f"#!/bin/sh\nsleep 60 &\necho $$ $! > '{pids}'\nwait\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(module, "TIME_LIMIT_S", 1.0)
    began = time.monotonic()
    assert git_context(repo) is None
    assert time.monotonic() - began < 10
    assert "longer than 1 s" in caplog.text
    limit = time.monotonic() + 10
    while any(_alive(pid) for pid in pids.read_text().split()):
        assert time.monotonic() < limit
        time.sleep(0.05)


# --- in a capsule ----------------------------------------------------------------


def _capture(tmp_path: Path, name: str, code: str) -> dict[str, object]:
    result = CaptureOrchestrator(base_dir=tmp_path / name).run([sys.executable, "-c", code])
    assert result.exit_code == 0
    loaded: dict[str, object] = yaml.safe_load((result.capsule_dir / "capsule.yaml").read_text())
    return loaded


def test_the_capsule_holds_the_state_from_before_the_workload(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    _git(repo, "remote", "add", "origin", "https://user@example.invalid/x.git")
    manifest = _capture(tmp_path, "on", "open('agent.py', 'w').write('changed')")
    assert manifest["git"] == {
        "commit_sha": _git(repo, "rev-parse", "HEAD"),
        "branch": "main",
        "dirty": False,
    }
    jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text())).validate(manifest)


def test_without_the_switch_the_manifest_is_what_it_was(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The only thing the switch adds is ``git``; without it the text is the same."""
    monkeypatch.chdir(repo)
    texts = {}
    for name in ("on", "off", "never"):
        if name == "off":
            monkeypatch.delenv(GIT_CAPTURE_ENV)
        if name == "never":  # the code as if this feature did not exist
            monkeypatch.setattr("novafabric.capture.orchestrator.git_context", lambda cwd: None)
        manifest = _capture(tmp_path, name, "pass")
        if name == "on":
            assert manifest.pop("git")
        assert "git" not in manifest
        text = yaml.safe_dump(manifest)
        # Ids, times and digests of a run differ from run to run.
        text = re.sub(r"[0-9A-HJKMNP-TV-Z]{26}|\b[0-9a-f]{16}\b|sha256:[0-9a-f]{64}", "ID", text)
        texts[name] = re.sub(r"'\d{4}-\d\d-\d\dT[^']*'|(duration_ms|size_bytes): \d+", "N", text)
    assert texts["on"] == texts["off"] == texts["never"]
