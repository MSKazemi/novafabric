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

"""No pipe into an early-exiting ``grep`` where ``pipefail`` is on.

``producer | grep -q pattern`` stops reading at the first match. When the producer
writes again after that (bash's ``printf`` writes one line per ``write()``), it is
killed by SIGPIPE, and under ``pipefail`` the pipeline then fails: a match is
reported as "absent". GitHub Actions runs every ``run:`` step as
``bash -eo pipefail``, and the release check once reported a release as having no
signed bundle this way. Use a here-string (``grep -q -- "$x" <<<"$list"``) or let
grep read everything (``grep pattern >/dev/null``).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
#: The arguments of a grep that reads from a pipe, up to the end of that command.
_PIPED_GREP = re.compile(r"\|\s*grep\b([^|;&)]*)")
#: A short-option cluster with q or m (-q, -qxF, -m1) or the long forms of either.
_EARLY_EXIT_OPTION = re.compile(
    r"^(?:-[A-Za-z0-9]*[qm][A-Za-z0-9]*|--(?:quiet|silent|max-count)\b.*)$"
)


def _pipefail_sources() -> list[Path]:
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    scripts = [
        p
        for p in sorted((ROOT / "scripts").rglob("*.sh"))
        if "pipefail" in p.read_text(encoding="utf-8", errors="replace")
    ]
    return workflows + scripts


def _early_exit(line: str) -> bool:
    if line.lstrip().startswith("#"):
        return False
    return any(
        _EARLY_EXIT_OPTION.match(token)
        for args in _PIPED_GREP.findall(line)
        for token in args.split()
    )


def _offenders(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if _early_exit(line)]


def test_the_sources_scanned_include_the_release_check_and_the_stop_hook() -> None:
    names = {p.name for p in _pipefail_sources()}
    assert {"verify-release.yml", "stop-scoped-tests.sh"} <= names


def test_no_pipe_into_grep_q_where_pipefail_is_on() -> None:
    found = {
        str(p.relative_to(ROOT)): hits
        for p in _pipefail_sources()
        if (hits := _offenders(p.read_text(encoding="utf-8", errors="replace")))
    }
    assert not found, f"pipe into an early-exiting grep under pipefail: {found}"


@pytest.mark.parametrize(
    "line",
    [
        'printf \'%s\\n\' "$assets" | grep -qxF "$1"',
        "git status --porcelain | grep -qE '\\.py$'",
        "echo x | grep --quiet x",
        "echo x | grep -E -q x",
        "echo x | grep -m1 x",
    ],
)
def test_the_guard_catches_the_hazard(line: str) -> None:
    assert _offenders(line) == [line]


@pytest.mark.parametrize(
    "line",
    [
        'grep -qxF -- "$1" <<<"$assets"',
        "git status --porcelain | grep -E '\\.py$' >/dev/null",
        "printf '%s\\n' \"$tags\" | grep -E '^v[0-9]+$' | sort -rV",
        "ls | grep -v quiet",
        "# not `printf | grep -q` (a comment)",
        "grep -q x file | sort",  # grep is the producer here, not the reader
    ],
)
def test_the_guard_accepts_the_safe_forms(line: str) -> None:
    assert _offenders(line) == []


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_the_hazard_is_real_a_later_write_turns_a_match_into_a_failure() -> None:
    # The producer writes the matching line, then writes again after grep -q has exited.
    hazard = "set -o pipefail; { echo a; sleep 0.3; echo b; } | grep -qx a"
    safe = 'set -o pipefail; list=$(printf "a\\nb"); grep -qx -- a <<<"$list"'
    assert subprocess.run(["bash", "-c", hazard], check=False, timeout=10).returncode == 141
    assert subprocess.run(["bash", "-c", safe], check=False, timeout=10).returncode == 0
