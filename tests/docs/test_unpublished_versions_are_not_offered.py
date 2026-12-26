"""No public text offers a version that does not exist.

0.123.0 was prepared, merged and then never tagged: PyPI, the images and the chart went from
0.122.0 to 0.124.0. Such a number stays behind in install commands, examples and "current
version" lines. The CHANGELOG section of the version says that it was never tagged; from there
this guard takes the version, so no version and no file is listed here.

The version may still be named where the same paragraph says that it was never published, and as
a reference to its CHANGELOG section or release note. The bump to the next version removes every
other mention, so mark a version as never tagged in the same commit as that bump. A version that
was tagged and not published (0.117.0) can be checked out, so "new in v0.117.0" stays correct.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from _public_tree import public_only

REPO = Path(__file__).resolve().parents[2]
_SECTION = re.compile(r"^## \[(\d+\.\d+\.\d+)\][^\n]*\n\s*(.+?)\n\s*\n", re.M | re.S)
_NEVER_TAGGED = re.compile(r"\b(?:not|never)\s+tagged\b", re.I)
_SAYS_SO = re.compile(r"\b(?:not|never)\s+(?:tagged\s+or\s+)?published\b", re.I)
#: History, test data, and lock files, where another package may have the same number.
_NOT_JUDGED = re.compile(r"CHANGELOG\.md|docs/releases/.*|tests/.*|(?:.*/)?[^/]*lock(?:\.json)?")


def _never_tagged(repo: Path) -> list[str]:
    """The versions whose CHANGELOG section begins by saying so."""
    changelog = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    return [version for version, first in _SECTION.findall(changelog) if _NEVER_TAGGED.search(first)]


def _offered(repo: Path, version: str) -> list[str]:
    """``path:line`` of each mention of *version* that a reader could take for a release."""
    found = subprocess.run(
        ["git", "grep", "-lIzF", version], cwd=repo, capture_output=True, text=True, check=False
    )
    assert found.returncode in (0, 1), found.stderr
    number = re.escape(version)
    mention = re.compile(rf"(?<![\d.]){number}(?!\.?\d)")
    reference = re.compile(rf"\[{number}\]|releases/v{number}\.md")
    offered = []
    for path in public_only(repo, [p for p in found.stdout.split("\0") if p]):
        if _NOT_JUDGED.fullmatch(path):
            continue
        line = 1
        # Split with the separators kept, to count lines.
        for block in re.split(r"(\n\s*\n)", (repo / path).read_text(encoding="utf-8")):
            if not _SAYS_SO.search(block):
                named = reference.sub(lambda m: " " * len(m[0]), block)
                offered += [f"{path}:{line + named.count(chr(10), 0, m.start())}"
                            for m in mention.finditer(named)]
            line += block.count("\n")
    return offered


def test_no_text_offers_a_version_that_was_never_tagged() -> None:
    versions = _never_tagged(REPO)
    assert versions, "no CHANGELOG section says 'never tagged': did its wording change?"
    offered = {version: _offered(REPO, version) for version in versions}
    assert not any(offered.values()), (
        "these name a version nobody can install; name a published one, or say in the same "
        f"paragraph that it was never published: { {v: o for v, o in offered.items() if o} }"
    )


@pytest.mark.parametrize(
    ("text", "lines"),
    [
        ("Intro.\n\nInstall it:\npip install novafabric==9.9.0\n", [4]),
        ("Beta: v9.9.0.\n\n9.9.0 was never\npublished.\n", [1]),
        ("Prepared as 9.9.0, which was never tagged or published.\n", []),
        ("See CHANGELOG `[9.9.0]` and [the note](docs/releases/v9.9.0.md).\n", []),
        ("Needs other 19.9.0, 9.9.01 or 9.9.0.1.\n", []),
    ],
)
def test_which_mentions_count(tmp_path: Path, text: str, lines: list[int]) -> None:
    (tmp_path / "CHANGELOG.md").write_text(
        "## [9.9.1] - 2026-01-02\n\nText.\n\n## [9.9.0] - 2026-01-01\n\n"
        "**Never tagged or\npublished.**\n\nMore.\n\n## [9.8.0] - 2025-12-31\n\nText.\n",
        encoding="utf-8",
    )
    (tmp_path / "page.md").write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A", "-f"], cwd=tmp_path, check=True)

    assert _never_tagged(tmp_path) == ["9.9.0"]
    assert _offered(tmp_path, "9.9.0") == [f"page.md:{line}" for line in lines]
