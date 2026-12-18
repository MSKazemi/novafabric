"""The CI guards judge the workflows the public repository ships, and no others.

``docs._workflow_files.public_workflow_paths`` drops a workflow file only when the git
ignores it. These tests pin both halves: an ignored file leaves the list, and a new,
uncommitted workflow stays in it, so the guards check it before it lands.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from _public_tree import is_public

from docs._workflow_files import public_workflow_paths

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

_GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, env=_GIT_ENV)


def _repo_with_workflows(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    workflows = repo / ".github" / "workflows"
    workflows.mkdir(parents=True)
    _git(repo, "init", "-q")
    for name in ("committed.yml", "new.yml", "mirror-only.yml"):
        (workflows / name).write_text("name: x\non: push\njobs: {}\n", encoding="utf-8")
    (repo / ".git" / "info" / "exclude").write_text(
        "**/.github/workflows/mirror-only.yml\n", encoding="utf-8"
    )
    _git(repo, "add", ".github/workflows/committed.yml")
    _git(repo, "commit", "-q", "-m", "fixture")
    return repo


def test_an_ignored_workflow_is_left_out_and_an_uncommitted_one_is_kept(tmp_path: Path) -> None:
    repo = _repo_with_workflows(tmp_path)
    names = [path.name for path in public_workflow_paths(repo)]
    assert names == ["committed.yml", "new.yml"]


def test_the_pattern_narrows_the_files_considered(tmp_path: Path) -> None:
    repo = _repo_with_workflows(tmp_path)
    (repo / ".github" / "workflows" / "other.yaml").write_text("name: y\n", encoding="utf-8")
    assert [p.name for p in public_workflow_paths(repo, "*.yml")] == ["committed.yml", "new.yml"]
    assert "other.yaml" in [p.name for p in public_workflow_paths(repo)]


def test_outside_a_git_repository_every_workflow_stays_under_the_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing ``git check-ignore`` must never make a guard silently skip a file."""
    plain = tmp_path / "plain"
    workflows = plain / ".github" / "workflows"
    workflows.mkdir(parents=True)
    for name in ("a.yml", "b.yml"):
        (workflows / name).write_text("name: x\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    assert [path.name for path in public_workflow_paths(plain)] == ["a.yml", "b.yml"]


def test_the_real_repository_keeps_every_workflow_its_git_tracks() -> None:
    """In this checkout, no tracked workflow is ever dropped (``check-ignore`` skips tracked files)."""
    repo = Path(__file__).resolve().parents[2]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = subprocess.run(
        ["git", "ls-files", ".github/workflows/*.yml", ".github/workflows/*.yaml"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    if out.returncode != 0:
        pytest.skip("not a git checkout")
    tracked = {Path(line).name for line in out.stdout.splitlines() if is_public(repo, line)}
    kept = {path.name for path in public_workflow_paths(repo)}
    assert tracked, "no tracked workflow found"
    assert tracked <= kept, sorted(tracked - kept)


def test_an_exported_git_location_from_a_hook_does_not_change_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hooks export GIT_DIR, GIT_WORK_TREE and GIT_INDEX_FILE; the helper must judge its own repo.

    Another repository's index that tracks the mirror-only path would otherwise make it
    look committed, and the guards would judge a file the public repository never ships.
    """
    repo = _repo_with_workflows(tmp_path)
    other = tmp_path / "other"
    (other / ".github" / "workflows").mkdir(parents=True)
    _git(other, "init", "-q")
    (other / ".github" / "workflows" / "mirror-only.yml").write_text("name: z\n", encoding="utf-8")
    _git(other, "add", ".github/workflows/mirror-only.yml")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_INDEX_FILE", str(other / ".git" / "index"))
    assert [path.name for path in public_workflow_paths(repo)] == ["committed.yml", "new.yml"]


def test_an_ignored_file_with_an_unusual_name_is_left_out(tmp_path: Path) -> None:
    """git quotes such names in its default output; the NUL-separated form matches them exactly."""
    repo = _repo_with_workflows(tmp_path)
    odd = "mirror \u00fcn\u00ef \"q\".yml"
    (repo / ".github" / "workflows" / odd).write_text("name: o\n", encoding="utf-8")
    exclude = repo / ".git" / "info" / "exclude"
    exclude.write_text(
        exclude.read_text(encoding="utf-8") + "**/.github/workflows/mirror*.yml\n", encoding="utf-8"
    )
    assert [path.name for path in public_workflow_paths(repo)] == ["committed.yml", "new.yml"]
