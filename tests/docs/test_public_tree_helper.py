"""``tests/_public_tree.py`` tells the public tree from a working tree's unpublished files.

The repository guards list files through it, so these cases pin the rule they rely on:
the classification files decide, a carve-out wins over a deny entry, a deny entry wins
over the allowlist, an unlisted root is unpublished, and with no classification at all
(a public clone) nothing is dropped.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from _public_tree import is_public, public_only, public_repository_slug, tracked_paths


def _write(repo: Path, allow: str, deny: str = "", carve: str = "") -> None:
    config = repo / ".dualgit"
    config.mkdir()
    (config / "public.allow").write_text(allow, encoding="utf-8")
    (config / "private.deny").write_text(deny, encoding="utf-8")
    (config / "public.carveout").write_text(carve, encoding="utf-8")


def test_without_a_classification_every_path_is_public(tmp_path: Path) -> None:
    assert is_public(tmp_path, "anything/at/all.py")
    assert public_only(tmp_path, ["a", "x/y"]) == ["a", "x/y"]
    assert public_repository_slug(tmp_path) is None


def test_the_allowlist_is_default_deny(tmp_path: Path) -> None:
    _write(tmp_path, "docs\nsrc\n")
    assert is_public(tmp_path, "docs/a.md")
    assert not is_public(tmp_path, "notes/a.md")
    assert not is_public(tmp_path, "README.md")


def test_deny_beats_the_allowlist_and_a_carve_out_beats_deny(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "docs\ntests\n",
        deny="# comment\nsecrets/\n*.pem\nCLAUDE.md\n",
        carve="tests/secrets\n",
    )
    assert not is_public(tmp_path, "docs/secrets/a.md")
    assert not is_public(tmp_path, "tests/keys/a.pem")
    assert not is_public(tmp_path, "docs/CLAUDE.md")
    assert is_public(tmp_path, "docs/CLAUDE.mdx")
    assert is_public(tmp_path, "tests/secrets/a.pem")


def test_tracked_paths_drops_unpublished_files(tmp_path: Path) -> None:
    _write(tmp_path, "docs\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("x", encoding="utf-8")
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "b.md").write_text("x", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A", "-f"], cwd=tmp_path, check=True)
    assert tracked_paths(tmp_path) == ["docs/a.md"]
    assert "notes/b.md" not in tracked_paths(tmp_path)
    assert tracked_paths(tmp_path, "docs") == ["docs/a.md"]


def test_the_public_repository_comes_from_the_package_metadata(tmp_path: Path) -> None:
    _write(tmp_path, "docs\n")
    (tmp_path / "pyproject.toml").write_text(
        '[project.urls]\nRepository = "https://github.com/acme/widget"\n', encoding="utf-8"
    )
    assert public_repository_slug(tmp_path) == "acme/widget"
