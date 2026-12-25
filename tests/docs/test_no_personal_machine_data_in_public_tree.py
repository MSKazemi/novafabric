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

"""Nothing tracked publicly may carry the maintainer's machine identity.

This is the third instance of one class: **a file that was never written to be
read by strangers ends up on a public surface because the directory around it is
published wholesale.** The first was a personal ``robots.txt`` copied into the
package. The second was ``ui/dashboard/src/data/schemas/``, published but guarded by
nothing. The third — found 2026-08-28 — was ``examples/capsules/minimal-run/``,
the flagship example a new user opens to learn the capsule format. It recorded:

* ``HOME: /home/mohsen``, ``USER: mohsen``, ``USERNAME: mohsen``
* a full ``PATH`` naming the maintainer's Cursor extensions and Claude plugin
  cache, down to version numbers
* a build path under ``.claude/worktrees/`` in ``outputs/stdout.txt``

None of it is a credential, so no secret scanner would fire. It is a *product*
defect as much as a privacy one: the example that teaches what NovaFabric
captures demonstrated it hoovering up one laptop's developer tooling, in a tool
whose pitch is disciplined redaction.

The sweep is over ``git ls-files`` — what the **public** remote actually carries
— never over the working tree, which in this dual-git checkout also holds the
private superset. That distinction is the whole point: the earlier community
audit found 151 dead public links precisely because it tested "file exists"
instead of "tracked publicly".

⚠ **A guard that greps for a string cannot be excluded from its own sweep by
accident.** This file quotes ``/home/mohsen`` twice — once in the prose above and
once in the pattern — so it matches itself. That was invisible when the guard was
first written and run, because an uncommitted file is not in ``git ls-files``:
the sweep's scope silently widened the moment the file was committed, and a test
that had just been proven red-green went red at HEAD. Verifying a
``git ls-files``-scoped check *before* committing it does not verify the state
that ships. This file is therefore skipped by name below.

``docs/releases/`` is **not** exempt. It was until 2026-12-17, on the reasoning that
a shipped release note should not be edited, and that exemption is how a path into a
private project under the maintainer's home stayed published. Removing a machine
path does not falsify what a release contained.

The maintainer's workspace layout (``~/scratch/<anything>``) is matched as well as
the absolute home path: written with ``~`` it names no user, so the home-directory
pattern never saw it. A cluster's ``/lustre/scratch/…`` is not matched.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from _public_tree import tracked_paths

REPO = Path(__file__).resolve().parents[2]

# The home directory, the workspace under it, and the bare username as a
# shell/YAML value. The bare word is too common to grep for on its own.
PERSONAL = re.compile(
    r"/home/mohsen\b|(?:~|\$HOME|\$\{HOME\})/scratch/|(?<=[=:] )mohsen$|(?<=[=:] )mohsen(?=\s)"
)

#: One of these is in every match of PERSONAL. A file with none of them is not searched:
#: the pattern's alternatives stop ``re`` from skipping ahead by itself.
PERSONAL_NEEDLES = ("mohsen", "/scratch/")

#: This file matches its own pattern; see the docstring.
SELF = "tests/docs/test_no_personal_machine_data_in_public_tree.py"

# Binary and lockfile noise that cannot meaningfully contain prose.
SKIP_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".pdf", ".woff2")


def _public_files() -> list[str]:
    return [p for p in tracked_paths(REPO) if not p.endswith(SKIP_SUFFIXES)]


def _leaks(text: str) -> list[str]:
    """``line  match`` for every leak in *text*."""
    if not any(needle in text for needle in PERSONAL_NEEDLES):
        return []
    return [
        f"{text.count(chr(10), 0, match.start()) + 1}  {match.group(0)}"
        for match in PERSONAL.finditer(text)
    ]


def test_the_sweep_is_not_vacuous() -> None:
    """A wrong cwd or a detached gitdir would make the sweep below pass on nothing."""
    files = _public_files()
    assert len(files) > 1000, f"expected the public tree, got {len(files)} files"
    assert "README.md" in files


@pytest.mark.parametrize(
    "text",
    [
        "cd ~/scratch/some-project",
        "`/home/mohsen/scratch/some-project/USAGE.md`",
        'cd "$HOME/scratch/some-project"',
        "ls ${HOME}/scratch/some-project",
        "USER: mohsen",
    ],
)
def test_the_pattern_matches_each_leak_form(text: str) -> None:
    assert PERSONAL.search(text)
    assert _leaks(f"first line\n{text}")[0].startswith("2  ")


@pytest.mark.parametrize(
    "text",
    [
        "export SHARED=/lustre/scratch/myproject",
        "HOME: /home/demo",
        "written to a scratch/ directory",
        "~/.novafabric/capsules/",
    ],
)
def test_the_pattern_leaves_neutral_paths_alone(text: str) -> None:
    assert not PERSONAL.search(text)


def test_no_publicly_tracked_file_carries_the_maintainers_machine_identity() -> None:
    offenders: list[str] = []

    for rel in _public_files():
        path = REPO / rel
        if rel == SELF or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        offenders.extend(f"{rel}:{leak}" for leak in _leaks(text))

    assert not offenders, (
        "publicly tracked files carry the maintainer's home directory or username. "
        "Replace with a neutral demo identity (/home/demo, USER: demo) rather than "
        "deleting the field — an example capsule with the field missing teaches the "
        "format wrong:\n  " + "\n  ".join(offenders)
    )
