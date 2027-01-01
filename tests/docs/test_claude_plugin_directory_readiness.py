"""Guard: what the plugin directory's published checks ask of ``integrations/claude-plugin/``.

The checks are described at https://claude.com/docs/plugins/pre-submission-checklist (read on
2027-01-01). Only the directory's own Validate step runs them all; ``claude plugin validate``
runs a subset and CI has no Claude Code binary. This module holds the rules that can be
checked from the files:

* no package launcher (``uvx``, ``npx``, ``pipx run`` and the like), which the directory
  blocks when the package is not pinned through a lockfile;
* no link that climbs out of the plugin folder, because the listing shows the README alone;
* the licence is in the folder people install, not only at the repository root;
* the README says what the skills run, download and send.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "integrations" / "claude-plugin"
DISCLOSURE = "## What the plugin runs, fetches and sends"

#: A launcher downloads a package and runs it.
LAUNCHER = re.compile(r"(?<![\w-])(uvx|npx|bunx|pipx run|pnpm dlx|yarn dlx)(?![\w-])")
#: A Markdown link whose target starts by leaving the current folder.
CLIMBING_LINK = re.compile(r"\]\(\.\.[/\\]")


def plugin_texts() -> dict[str, str]:
    return {
        str(path.relative_to(PLUGIN)): path.read_text(encoding="utf-8")
        for path in sorted(PLUGIN.rglob("*"))
        if path.is_file() and path.suffix in {".md", ".json"}
    }


def launcher_problems(texts: dict[str, str]) -> list[str]:
    return [
        f"{name}: package launcher {match.group(1)!r}"
        for name, text in texts.items()
        for match in LAUNCHER.finditer(text)
    ]


def link_problems(texts: dict[str, str]) -> list[str]:
    return [
        f"{name}: a link leaves the plugin folder"
        for name, text in texts.items()
        if name == "README.md" and CLIMBING_LINK.search(text)
    ]


def disclosure_problems(readme: str) -> list[str]:
    """Programs a skill tells Claude to run that the disclosure section does not name."""
    if DISCLOSURE not in readme:
        return [f"README.md has no section {DISCLOSURE!r}"]
    section = readme.split(DISCLOSURE, 1)[1].split("\n## ", 1)[0]
    problems = [
        f"the disclosure does not name the skill {skill.name!r}"
        for skill in sorted((PLUGIN / "skills").iterdir())
        if skill.is_dir() and f"`{skill.name}`" not in section
    ]
    for program in ("pip", "uv", "nova", "claude mcp", "helm", "kubectl", "curl", "docker", "make"):
        if not re.search(rf"`{re.escape(program)}\b", section):
            problems.append(f"the disclosure does not name the command {program!r}")
    return problems


def test_the_plugin_uses_no_package_launcher() -> None:
    assert launcher_problems(plugin_texts()) == []


def test_a_package_launcher_is_reported() -> None:
    assert launcher_problems({"s.md": "run `uvx some-package serve`"}) != []
    assert launcher_problems({"s.md": "npx -y pkg@1.2.3"}) != []
    assert launcher_problems({"s.md": "the uvxy tool"}) == []


def test_the_readme_links_stay_usable_outside_the_repository() -> None:
    assert link_problems(plugin_texts()) == []
    assert link_problems({"README.md": "see [x](../../docs/a.md)"}) != []


def test_the_plugin_folder_carries_the_repository_licence() -> None:
    assert (PLUGIN / "LICENSE").read_bytes() == (REPO / "LICENSE").read_bytes()


def test_the_readme_says_what_the_skills_run_download_and_send() -> None:
    readme = (PLUGIN / "README.md").read_text(encoding="utf-8")
    assert disclosure_problems(readme) == []
    assert disclosure_problems(readme.replace(DISCLOSURE, "## Other")) != []
    assert disclosure_problems(readme.replace("`curl`", "a tool")) != []
