# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Where a changelog entry may live, for the guards that read the changelog.

A change adds ``changelog.d/<slug>.md`` and a maintainer folds the fragments into
``CHANGELOG.md`` at release time (``scripts/fold-changelog.py``). Until then an entry is in a
fragment, afterwards in ``CHANGELOG.md``. A guard that asks "does the changelog say X" or "does
no changelog entry say Y" must look in both, or it passes for the wrong reason before a release
and fails for the right one after it.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["changelog_sections", "changelog_text", "changelog_texts"]

_REPO = Path(__file__).resolve().parents[1]
_NOT_ENTRIES = {"README.md", ".gitkeep"}


def changelog_texts(root: Path = _REPO) -> list[str]:
    """``CHANGELOG.md`` first, then each pending fragment (sorted by name), as written."""
    texts = [(root / "CHANGELOG.md").read_text(encoding="utf-8")]
    folder = root / "changelog.d"
    if folder.is_dir():
        for path in sorted(folder.glob("*.md")):
            if path.name not in _NOT_ENTRIES:
                texts.append(path.read_text(encoding="utf-8"))
    return texts


def changelog_text(root: Path = _REPO) -> str:
    """The changelog and the pending fragments as one text."""
    return "\n".join(changelog_texts(root))


def changelog_sections(root: Path = _REPO) -> list[str]:
    """Each ``## [...]`` section of ``CHANGELOG.md`` and each pending fragment, one item apiece."""
    changelog, *fragments = changelog_texts(root)
    return [*changelog.split("\n## [")[1:], *fragments]
