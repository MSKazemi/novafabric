"""Guard: the Claude Code skills reach users by the route the docs name (#247).

The audit and debug skills live in ``integrations/claude-plugin/skills/``. That tree is
not under ``src/novafabric``, so the wheel does not carry it unless ``pyproject.toml``
maps it in. Users receive it two ways: the plugin marketplace (a git clone of the repo,
via the root ``.claude-plugin/marketplace.json``) and the sdist. This module pins that
contract from ``pyproject.toml`` and the on-disk tree, with no build, install or network:

* each skill directory holds a ``SKILL.md`` whose front-matter ``name`` equals the
  directory name, and the audit and debug skills exist;
* the marketplace entry's ``source`` resolves to a directory with a ``plugin.json``;
* no sdist ``exclude`` entry removes the plugin tree (so the sdist carries the skills);
* the wheel config is all-or-nothing: it either maps every skill file in, or maps none
  and the plugin README does not tell users to ``pip install`` the skills.

The exclusion check is proven non-vacuous against a deliberately broken exclude list.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "integrations" / "claude-plugin"
SKILLS = PLUGIN / "skills"
REQUIRED = ("novafabric-audit", "novafabric-debug")
PLUGIN_ROOT = "integrations/claude-plugin"


def _hatch() -> dict[str, dict[str, object]]:
    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    return data["tool"]["hatch"]["build"]["targets"]  # type: ignore[no-any-return]


def _skill_files() -> list[Path]:
    return sorted(SKILLS.glob("*/SKILL.md"))


def _front_matter_name(path: Path) -> str | None:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            return None
        if line.startswith("name:"):
            return line.split(":", 1)[1].strip()
    return None


def _excluded(path: str, excludes: list[str]) -> list[str]:
    """The anchored sdist exclude entries that remove ``path`` (repo-relative)."""
    hits = []
    for entry in excludes:
        anchor = entry.lstrip("/")
        if entry.startswith("/") and (path == anchor or path.startswith(anchor + "/")):
            hits.append(entry)
    return hits


def _wheel_mapped_paths(wheel: dict[str, object]) -> set[str]:
    """Repo-relative source paths the wheel config pulls in from the plugin tree."""
    mapped: set[str] = set()
    force = wheel.get("force-include", {})
    if isinstance(force, dict):
        mapped |= {str(k) for k in force if str(k).startswith(PLUGIN_ROOT)}
    for key in ("include", "packages"):
        value = wheel.get(key, [])
        if isinstance(value, list):
            mapped |= {str(v) for v in value if str(v).startswith(PLUGIN_ROOT)}
    return mapped


def test_required_skills_exist_with_matching_front_matter() -> None:
    names = {p.parent.name for p in _skill_files()}
    assert set(REQUIRED) <= names, f"missing skills: {set(REQUIRED) - names}"
    for path in _skill_files():
        assert _front_matter_name(path) == path.parent.name, path


def test_marketplace_source_resolves_to_the_plugin() -> None:
    market = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text("utf-8"))
    sources = [p["source"] for p in market["plugins"]]
    assert "./" + PLUGIN_ROOT in sources
    for source in sources:
        manifest = REPO / source / ".claude-plugin" / "plugin.json"
        assert manifest.is_file(), manifest
        assert (REPO / source / "skills").is_dir()


def test_sdist_excludes_do_not_remove_the_skills() -> None:
    excludes = list(_hatch()["sdist"]["exclude"])  # type: ignore[call-overload]
    for path in _skill_files():
        rel = path.relative_to(REPO).as_posix()
        assert not _excluded(rel, excludes), f"{rel} is removed from the sdist by {_excluded(rel, excludes)}"


def test_exclusion_check_is_not_vacuous() -> None:
    rel = (SKILLS / "novafabric-audit" / "SKILL.md").relative_to(REPO).as_posix()
    assert _excluded(rel, ["/integrations"]) == ["/integrations"]
    assert _excluded(rel, ["/" + PLUGIN_ROOT]) == ["/" + PLUGIN_ROOT]
    assert _excluded(rel, ["/design", "/.claude-plugin"]) == []


def test_wheel_ships_all_skill_files_or_none_and_docs_do_not_claim_pip() -> None:
    wheel = _hatch()["wheel"]
    mapped = _wheel_mapped_paths(wheel)
    if mapped:
        for path in _skill_files():
            rel = path.relative_to(REPO).as_posix()
            assert any(rel == m or rel.startswith(m.rstrip("*/") + "/") for m in mapped), (
                f"{rel} is not mapped into the wheel while its siblings are"
            )
    else:
        readme = (PLUGIN / "README.md").read_text(encoding="utf-8").lower()
        assert "pip install" not in readme, (
            "the plugin README tells users to pip install, but the wheel does not carry the skills"
        )
