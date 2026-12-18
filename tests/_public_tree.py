# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The files the public repository carries, as the repository guards should see them.

The guards in ``tests/docs`` and ``tests/deploy`` judge what a reader of the public
repository receives, and they list those files with ``git ls-files``. In a public clone
that is exactly the public tree. In a working tree whose git also tracks material that
is never published, ``git ls-files`` lists that material too, and a guard written for the
public tree then fails on files nobody outside the maintainers will ever receive.

This module is the one place that tells the two apart. It reads the classification the
repository itself keeps in ``.dualgit/`` and applies the same rule as ``dualgit doctor``:

1. a path under a ``public.carveout`` entry is public;
2. else a path matching a ``private.deny`` entry is private;
3. else a path whose first component is not listed in ``public.allow`` is private
   (the allowlist is default-deny).

A repository with no ``.dualgit/public.allow`` (a public clone does not carry it) has no
private tree, so every tracked file is public and this module changes nothing. Nothing is
hard-coded here: a new private directory is excluded by listing it in ``.dualgit/``, the
same edit that keeps it out of the public remote.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from functools import lru_cache
from pathlib import Path

_CONFIG_DIR = ".dualgit"


def _entries(path: Path) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]


def _deny_regex(entry: str) -> str:
    """The ``dualgit`` reading of a ``private.deny`` entry, as a regular expression."""
    if entry.endswith("/"):
        return rf"(^|/){re.escape(entry.rstrip('/'))}/"
    if entry.startswith("*."):
        return rf"{re.escape(entry[1:])}$"
    return rf"(^|/){re.escape(entry)}$"


@lru_cache(maxsize=8)
def _rules(
    repo: Path,
) -> tuple[frozenset[str], re.Pattern[str] | None, re.Pattern[str] | None] | None:
    """(allowed roots, deny pattern, carve-out pattern), or None when there is no split."""
    config = repo / _CONFIG_DIR
    allow = _entries(config / "public.allow")
    if not allow:
        return None
    deny = _entries(config / "private.deny")
    carve = _entries(config / "public.carveout")
    deny_re = re.compile("|".join(_deny_regex(e) for e in deny)) if deny else None
    carve_re = (
        re.compile("|".join(rf"^{re.escape(e.rstrip('/'))}(/|$)" for e in carve)) if carve else None
    )
    return frozenset(e.rstrip("/") for e in allow), deny_re, carve_re


def is_public(repo: Path, rel_path: str) -> bool:
    """Whether ``rel_path`` (repo-relative, ``/``-separated) belongs to the public tree."""
    rules = _rules(repo)
    if rules is None:
        return True
    allowed, deny_re, carve_re = rules
    if carve_re is not None and carve_re.search(rel_path):
        return True
    if deny_re is not None and deny_re.search(rel_path):
        return False
    return rel_path.split("/", 1)[0] in allowed


def public_only(repo: Path, rel_paths: list[str]) -> list[str]:
    """``rel_paths`` without the paths that are private; order is kept."""
    return [p for p in rel_paths if is_public(repo, p)]


def tracked_paths(repo: Path, *pathspecs: str) -> list[str]:
    """``git ls-files -- pathspecs`` in ``repo``, limited to the public tree."""
    cmd = ["git", "ls-files", "-z"]
    if pathspecs:
        cmd += ["--", *pathspecs]
    result = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=True)
    return public_only(repo, [p for p in result.stdout.split("\0") if p])


def public_repository_slug(repo: Path) -> str | None:
    """``owner/name`` of the public repository, when ``origin`` is not it; else ``None``.

    A working tree that also tracks unpublished files may have an ``origin`` that is the
    other repository. The package metadata names the public one (``Repository`` under
    ``[project.urls]``), so a guard that compares a file with the public remote asks here
    first. Without a ``.dualgit/`` split there is nothing to translate and ``None`` tells
    the caller to read ``origin`` as before.
    """
    if _rules(repo) is None:
        return None
    try:
        data = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
        url = data["project"]["urls"]["Repository"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return None
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(\.git)?/?$", url)
    return match.group(1) if match else None
