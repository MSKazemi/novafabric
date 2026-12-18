"""The workflow files the public repository ships, as the CI guards should see them.

A maintainer's working tree can also hold workflow files that the public git ignores,
for example when a private mirror shares the tree. Those files are not part of the
public repository, so a guard about its CI must not judge them: before this helper,
such a file failed four guards on every local run and never in CI.

A file the git has not been told about, but does not ignore, stays in the list, so a
new workflow is checked before it is committed. In a plain public clone nothing under
``.github/workflows/`` is ignored, so CI sees exactly what ``glob`` returns.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from _public_tree import is_public


def _ignored(repo: Path, rel_paths: list[str]) -> frozenset[str]:
    """The paths, of ``rel_paths``, that the repository's git ignores.

    ``git check-ignore`` exits 0 when it printed ignored paths, 1 when none is ignored,
    and 128 on error (no git, not a repository). Only exit 0 removes anything, so a
    failure keeps every file under the guards rather than silently dropping one.
    """
    if not rel_paths:
        return frozenset()
    # Judge ``repo`` itself: a hook exports GIT_DIR, GIT_WORK_TREE and GIT_INDEX_FILE, and
    # another repository's index would make an ignored path look tracked. Global and
    # system config are left out too, so a developer's ``core.excludesFile`` cannot hide
    # a new workflow; the repository's own ``.git/info/exclude`` still applies.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    try:
        proc = subprocess.run(
            ["git", "check-ignore", "--stdin", "-z"],
            cwd=repo,
            input="\0".join(rel_paths) + "\0",
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return frozenset()
    if proc.returncode != 0:
        return frozenset()
    return frozenset(name for name in proc.stdout.split("\0") if name)


def _not_ignored(repo: Path, paths: list[Path]) -> list[Path]:
    rel = [path.relative_to(repo).as_posix() for path in paths]
    ignored = _ignored(repo, rel)
    return [
        path
        for path, name in zip(paths, rel, strict=True)
        if name not in ignored and is_public(repo, name)
    ]


def public_workflow_paths(repo: Path, pattern: str = "*.y*ml") -> list[Path]:
    """Sorted workflow files under ``repo/.github/workflows`` that the git does not ignore."""
    workflows = repo / ".github" / "workflows"
    return _not_ignored(repo, sorted(workflows.glob(pattern)))


def public_action_paths(repo: Path) -> list[Path]:
    """Sorted action metadata files under ``repo/.github/actions`` that the git does not ignore.

    GitHub reads a local action's metadata from ``action.yml`` or ``action.yaml`` in the
    action's directory, at any depth under ``.github/actions/``.
    """
    actions = repo / ".github" / "actions"
    found = {*actions.glob("**/action.yml"), *actions.glob("**/action.yaml")}
    return _not_ignored(repo, sorted(found))
