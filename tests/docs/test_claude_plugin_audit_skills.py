"""Guard: the audit and debug skills stay read-only, and name only real MCP tools (#247).

``integrations/claude-plugin/skills/novafabric-audit`` and ``novafabric-debug`` tell
Claude Code to answer from the read-only MCP evidence server. What this module holds,
with no network, no model API and no Claude Code binary:

* each skill exists, and its tool names and the arguments it lists are the ones
  ``novafabric.mcp.evidence_server.TOOLS`` declares (a renamed tool or argument fails
  here, not in a user's session);
* every tool the skills name is declared ``readOnlyHint`` by the server;
* no fenced code block in either skill runs a command that re-runs, rewrites, deletes or
  publishes, and an inline mention of one sits in a paragraph that forbids it;
* each skill separates recorded evidence, derived inference and unknown or unsupported
  operations, and the audit skill carries the tamper-negative and zero-call examples;
* the checks themselves reject a deliberately broken fixture (non-vacuity).

The examples' fields are compared with a real server result in
``tests/mcp_evidence_server/test_plugin_skill_examples.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from novafabric.mcp.evidence_server import TOOLS

REPO = Path(__file__).resolve().parents[2]
SKILLS = REPO / "integrations" / "claude-plugin" / "skills"
SKILL_NAMES = ("novafabric-audit", "novafabric-debug")

#: Commands that re-run the agent, rewrite a capsule, or write or publish evidence.
FORBIDDEN_COMMANDS = (
    "replay",
    "redact",
    "seal",
    "capture",
    "export-evidence",
    "delete",
    "retention",
    "serve",
    "server",
)
#: A paragraph that mentions a forbidden command must also say it is not to be run.
REFUSAL = re.compile(r"\b(never|do not|ask)\b", re.I)
PARTS = ("Recorded evidence", "Derived inference", "Unknown or unsupported")

_TOOL_NAMES = {tool["name"]: tool for tool in TOOLS}
_MCP_REF = re.compile(r"mcp__[A-Za-z0-9-]+__([a-z_]+)")
_TABLE_ROW = re.compile(r"^\|\s*`([a-z_]+)`\s*\|\s*([^|]*)\|", re.M)
_FENCED = re.compile(r"^```[^\n]*\n(.*?)^```", re.M | re.S)
_NOVA_CMD = re.compile(r"(?<![\w/.-])nova\s+([a-z][a-z0-9-]*)")


def skill_text(name: str) -> str:
    return (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")


def tool_problems(text: str) -> list[str]:
    """Tool names or arguments the skill uses that the server does not declare."""
    problems: list[str] = []
    for tool in _MCP_REF.findall(text):
        if tool not in _TOOL_NAMES:
            problems.append(f"unknown MCP tool {tool!r}")
    for tool, cell in _TABLE_ROW.findall(text):
        if tool not in _TOOL_NAMES:
            continue  # another kind of table row
        declared = set(_TOOL_NAMES[tool]["inputSchema"]["properties"])
        for arg in re.findall(r"`([a-z_]+)`", cell):
            if arg not in declared:
                problems.append(f"{tool}: argument {arg!r} is not declared")
    return problems


def mutating_problems(text: str) -> list[str]:
    """Commands in the skill that could change or re-run something, without a refusal."""
    problems: list[str] = []
    for block in _FENCED.findall(text):
        for command in _NOVA_CMD.findall(block):
            if command in FORBIDDEN_COMMANDS:
                problems.append(f"fenced block runs `nova {command}`")
    for paragraph in re.split(r"\n\s*\n", _FENCED.sub("", text)):
        for command in set(_NOVA_CMD.findall(paragraph)):
            if command in FORBIDDEN_COMMANDS and not REFUSAL.search(paragraph.replace("*", "")):
                problems.append(f"`nova {command}` mentioned without forbidding it")
    return problems


def part_problems(text: str) -> list[str]:
    return [f"missing the {part!r} part" for part in PARTS if f"**{part}" not in text]


@pytest.mark.parametrize("name", SKILL_NAMES)
def test_skill_exists_and_names_only_declared_tools(name: str) -> None:
    text = skill_text(name)
    assert tool_problems(text) == []
    named = set(re.findall(r"`(list_capsules|get_capsule_summary|verify_capsule)`", text))
    assert named, "the skill no longer names any evidence tool"


def test_the_audit_skill_lists_all_three_tools_with_their_arguments() -> None:
    rows = dict(_TABLE_ROW.findall(skill_text("novafabric-audit")))
    assert set(rows) == set(_TOOL_NAMES)
    for tool, cell in rows.items():
        listed = set(re.findall(r"`([a-z_]+)`", cell))
        assert listed == set(_TOOL_NAMES[tool]["inputSchema"]["properties"]), tool


@pytest.mark.parametrize("name", SKILL_NAMES)
def test_every_tool_the_skills_name_is_read_only(name: str) -> None:
    text = skill_text(name)
    for tool in set(re.findall(r"`(list_capsules|get_capsule_summary|verify_capsule)`", text)):
        annotations = _TOOL_NAMES[tool]["annotations"]
        assert annotations["readOnlyHint"] is True
        assert annotations["destructiveHint"] is False


@pytest.mark.parametrize("name", SKILL_NAMES)
def test_skill_runs_nothing_that_changes_or_replays(name: str) -> None:
    assert mutating_problems(skill_text(name)) == []


@pytest.mark.parametrize("name", SKILL_NAMES)
def test_skill_separates_recorded_inferred_and_unknown(name: str) -> None:
    assert part_problems(skill_text(name)) == []


def test_the_audit_skill_carries_the_tamper_and_zero_call_examples() -> None:
    text = skill_text("novafabric-audit")
    assert "### Example: tampered capsule" in text
    assert "### Example: zero recorded model calls" in text
    assert "compares nothing" in text


@pytest.mark.parametrize("name", SKILL_NAMES)
def test_skill_does_not_pre_approve_tools(name: str) -> None:
    frontmatter = skill_text(name).split("---", 2)[1]
    assert "allowed-tools" not in frontmatter


# -- non-vacuity: each check rejects the defect it exists to catch ----------------


def test_an_unknown_tool_or_argument_is_reported() -> None:
    assert tool_problems("use mcp__x__delete_capsule") == ["unknown MCP tool 'delete_capsule'"]
    row = "| `verify_capsule` | `capsule`, `force` | x |"
    assert tool_problems(row) == ["verify_capsule: argument 'force' is not declared"]


def test_a_mutating_command_is_reported() -> None:
    assert mutating_problems("```bash\nnova replay <dir>\n```") == [
        "fenced block runs `nova replay`"
    ]
    assert mutating_problems("Run `nova redact <dir>` to clean it.") == [
        "`nova redact` mentioned without forbidding it"
    ]
    assert mutating_problems("Never run `nova redact <dir>`.") == []
    assert mutating_problems("```bash\nnova verify <dir>\n```") == []


def test_a_missing_part_is_reported() -> None:
    assert part_problems("**Recorded evidence** and **Derived inference** only") == [
        "missing the 'Unknown or unsupported' part"
    ]
