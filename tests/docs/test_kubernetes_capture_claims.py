"""Public pages claim no more for ``--runner kubernetes`` than the runner does.

The runner puts no capture hooks into the pod, and what it knows about the
machine is the submitting one. When a test here goes red because in-pod capture
landed, update the pages in the same change.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from novafabric.runners import KubernetesRunner

REPO_ROOT = Path(__file__).resolve().parents[2]
#: Pages that describe what the runner does; each must state the gap.
RUNNER_PAGES = (
    "docs/cli-reference.md",
    "docs/concepts.md",
    "docs/operator-guide.md",
    "docs/user-guide.md",
)
_GAP = re.compile(r"no\s+model\s+or\s+tool\s+calls")
_COMMAND = re.compile(r"nova capture[\s\\>]+--runner[ =]kubernetes")


def _read(path: str) -> str:
    return (REPO_ROOT / path).read_text(encoding="utf-8")


def _public_pages() -> list[str]:
    tracked = subprocess.run(
        ["git", "ls-files", "*.md"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    # Release notes, the changelog and SECURITY.md's advisories are history: they
    # describe their own version.
    history = ("docs/releases/", "changelog.d/", "CHANGELOG.md", "SECURITY.md", "design/")
    return [p for p in tracked if not p.startswith(history)]


def test_the_runner_still_has_no_wire_capture() -> None:
    assert KubernetesRunner.wire_capture_gap, (
        "in-pod capture seems to exist now: update " + ", ".join(RUNNER_PAGES)
    )


@pytest.mark.parametrize("page", RUNNER_PAGES)
def test_a_page_that_describes_the_runner_states_the_gap(page: str) -> None:
    assert _GAP.search(_read(page)), f"{page} must say: no model or tool calls"


def test_every_page_that_shows_the_command_states_the_gap() -> None:
    silent = [
        page
        for page in _public_pages()
        if _COMMAND.search(text := _read(page))
        and not (_GAP.search(text) or "hooks into the pod" in text)
    ]
    assert silent == []


def test_the_operator_guide_section_matches_the_runner() -> None:
    text = _read("docs/operator-guide.md")
    section = text[text.index("### 3.4 Kubernetes") :]
    section = section[: section.index("#### `nova capture` inside the pod")]
    flat = " ".join(section.replace("\n> ", "\n").split())

    assert "**Experimental.**" in flat
    assert "environment lock describes the machine that ran `nova`" in flat
    assert "stdout and stderr together" in flat
    assert "OutcomeUnknown" in flat
    # Stale since the runner reads the container's exit code.
    assert "does not surface the workload's exact exit code" not in text
