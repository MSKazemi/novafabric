"""The install page's commands must not pin a release or need a GitHub login.

A literal version in a copy-paste command goes stale at the next release without
anything failing: ``V=0.110.0`` stayed on the page for eleven releases. Prose may
still name a version, because a statement about an old release stays true.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PAGE = REPO_ROOT / "docs" / "installation.md"

_PINNED_RELEASE = re.compile(
    r"(?:\bV=|--version[ =]|novafabric==|novafabric-compose-|novafabric-|novafabric:|\bv)"
    r"[\"']?\d+\.\d+\.\d+"
)


def _commands() -> str:
    blocks = re.findall(
        r"^[ \t]*```(?:bash|sh)\n(.*?)^[ \t]*```", PAGE.read_text(encoding="utf-8"), re.M | re.S
    )
    assert blocks, "docs/installation.md has no shell blocks"
    return "\n".join(blocks)


def test_no_command_pins_a_release_version() -> None:
    pinned = [line for line in _commands().splitlines() if _PINNED_RELEASE.search(line)]
    assert not pinned, f"use $V, not a literal release version: {pinned}"


def test_no_download_needs_a_github_login() -> None:
    assert not re.search(r"\bgh (release|api|auth)\b", _commands())


def test_downloaded_asset_names_are_the_ones_the_release_workflow_attaches() -> None:
    commands = _commands()
    workflow = (REPO_ROOT / ".github" / "workflows" / "verify-release.yml").read_text(
        encoding="utf-8"
    )
    for name in ("novafabric-compose-$V.tar.gz", "novafabric-compose-$V.tar.gz.sigstore.json"):
        assert name in commands
    assert "novafabric-compose-" in workflow and ".sigstore.json" in workflow
