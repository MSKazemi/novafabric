"""Guard: the audit and debug skills stay read-only, and name only real MCP tools (#247).

``integrations/claude-plugin/skills/novafabric-audit`` and ``novafabric-debug`` tell
Claude Code to answer from the read-only MCP evidence server. What this module holds,
with no network, no model API and no Claude Code binary:

* each skill exists, and its tool names and the arguments it lists are the ones
  ``novafabric.mcp.evidence_server.TOOLS`` declares (a renamed tool or argument fails
  here, not in a user's session);
* every tool the skills name is declared ``readOnlyHint`` by the server;
* the only ``nova`` commands either skill runs are ``validate``, ``verify`` and ``mcp``
  (an allowlist, so a new destructive subcommand cannot slip past a denylist), with
  ``mcp`` limited to ``mcp serve`` and without ``--write``, which rewrites a capsule; a
  fenced block holds nothing else and chains nothing on, and an inline mention of any other
  command or of ``--write`` sits in a sentence that forbids it (``--help`` aside);
* the debug skill's error table names exactly the codes the server can return;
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

from novafabric.mcp.evidence_server import (
    CALL_TIMEOUT,
    RESPONSE_TOO_LARGE,
    SERVER_BUSY,
    TOOL_INTERNAL_ERROR,
    TOOLS,
)
from novafabric.mcp.evidence_tools import ERROR_CODES

REPO = Path(__file__).resolve().parents[2]
SKILLS = REPO / "integrations" / "claude-plugin" / "skills"
SKILL_NAMES = ("novafabric-audit", "novafabric-debug")

#: The only ``nova`` commands the skills may tell Claude to run. Each reads the capsule
#: without changing it (both CLI checks may still send configured events; the skills say so).
ALLOWED_COMMANDS = frozenset({"validate", "verify", "mcp"})
#: A sentence that mentions any other command must say it is not to be run.
REFUSAL = re.compile(r"\b(never|do not|don't|not)\b", re.I)
PARTS = ("Recorded evidence", "Derived inference", "Unknown or unsupported")

_TOOL_NAMES = {tool["name"]: tool for tool in TOOLS}
_MCP_REF = re.compile(r"mcp__[A-Za-z0-9-]+__([a-z_]+)")
_EVIDENCE_TOOL = re.compile(r"`(" + "|".join(_TOOL_NAMES) + r")`")
_TABLE_ROW = re.compile(r"^\|\s*`([a-z_]+)`\s*\|\s*([^|]*)\|", re.M)
_FENCED = re.compile(r"^```[^\n]*\n(.*?)^```", re.M | re.S)
_NOVA_CMD = re.compile(r"(?<![\w/.-])nova\s+([a-z][a-z0-9-]*)(\s+--help\b)?")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n\s*\n")
#: ``nova mcp`` has other subcommands; the skills use only the evidence server.
_OTHER_MCP = re.compile(r"(?<![\w/.-])nova\s+mcp\s+(?!serve\b)([a-z][a-z0-9-]*)(\s+--help\b)?")
#: An allowed command with this option rewrites the capsule (``validate --schemas --write``).
_WRITE_OPTION = re.compile(r"(?<![\w-])--write(?![\w-])")
#: A second command, or a redirection, after an allowed one.
_SHELL_JOIN = re.compile(r"[;&|`]|\$\(|(?:^|\s)\d?>")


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
    """Commands outside the allowlist that the skill runs, or mentions without forbidding."""
    problems: list[str] = []
    for block in re.findall(r"^```(\w*)\n(.*?)^```", text, re.M | re.S):
        if block[0] == "json":
            continue
        for line in block[1].splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = _NOVA_CMD.match(line)
            if (
                not match
                or match.group(1) not in ALLOWED_COMMANDS
                or _OTHER_MCP.search(line)
                or _WRITE_OPTION.search(line)
                or _SHELL_JOIN.search(line)
            ):
                problems.append(f"fenced block runs {line.split()[0]!r}: {line[:60]}")
    for sentence in _SENTENCE.split(_FENCED.sub("", text)):
        plain = sentence.replace("*", "")
        for command, help_flag in _NOVA_CMD.findall(plain):
            if command in ALLOWED_COMMANDS or help_flag:
                continue
            if not REFUSAL.search(plain):
                problems.append(f"`nova {command}` mentioned without forbidding it")
        if REFUSAL.search(plain):
            continue
        for command, help_flag in _OTHER_MCP.findall(plain):
            if not help_flag:
                problems.append(f"`nova mcp {command}` mentioned without forbidding it")
        if _WRITE_OPTION.search(plain):
            problems.append("`--write` mentioned without forbidding it")
    return problems


def part_problems(text: str) -> list[str]:
    return [f"missing the {part!r} part" for part in PARTS if f"**{part}" not in text]


@pytest.mark.parametrize("name", SKILL_NAMES)
def test_skill_exists_and_names_only_declared_tools(name: str) -> None:
    text = skill_text(name)
    assert tool_problems(text) == []
    named = set(_EVIDENCE_TOOL.findall(text))
    assert named, "the skill no longer names any evidence tool"


def test_the_audit_skill_lists_every_tool_with_its_arguments() -> None:
    rows = dict(_TABLE_ROW.findall(skill_text("novafabric-audit")))
    assert set(rows) == set(_TOOL_NAMES)
    for tool, cell in rows.items():
        listed = set(re.findall(r"`([a-z_]+)`", cell))
        assert listed == set(_TOOL_NAMES[tool]["inputSchema"]["properties"]), tool


@pytest.mark.parametrize("name", SKILL_NAMES)
def test_every_tool_the_skills_name_is_read_only(name: str) -> None:
    text = skill_text(name)
    for tool in set(_EVIDENCE_TOOL.findall(text)):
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
        "fenced block runs 'nova': nova replay <dir>"
    ]
    # Found by review: each passed the earlier denylist-and-paragraph check.
    assert mutating_problems("```bash\nnova erasure apply x\n```") != []
    assert mutating_problems("```bash\nnova verify x\nrm -rf caps\n```") == [
        "fenced block runs 'rm': rm -rf caps"
    ]
    assert mutating_problems("Run `nova replay <dir>` and ask the user what changed.") == [
        "`nova replay` mentioned without forbidding it"
    ]
    assert mutating_problems("Read `nova capture --help` first.") == []
    assert mutating_problems("Run `nova redact <dir>` to clean it.") == [
        "`nova redact` mentioned without forbidding it"
    ]
    assert mutating_problems("Never run `nova redact <dir>`.") == []
    assert mutating_problems("```bash\nnova verify <dir>\n```") == []


def test_an_allowed_command_that_writes_or_chains_is_reported() -> None:
    for line in (
        "nova validate --schemas --write <dir>",
        "nova mcp scan",
        "nova verify <dir> && rm -rf <dir>",
        "nova verify <dir>; nova redact <dir>",
        "nova verify <dir> > <dir>/capsule.yaml",
    ):
        assert mutating_problems(f"```bash\n{line}\n```") != [], line
    assert mutating_problems("Run `nova validate --schemas --write <dir>` first.") == [
        "`--write` mentioned without forbidding it"
    ]
    assert mutating_problems("Run `nova mcp scan` first.") == [
        "`nova mcp scan` mentioned without forbidding it"
    ]
    assert mutating_problems("Never add `--write` to `nova validate`.") == []
    assert mutating_problems("```bash\nnova mcp serve --scope <dir>\n```") == []
    assert mutating_problems("```bash\nnova validate --schemas <dir>\n```") == []


@pytest.mark.parametrize("name", SKILL_NAMES)
def test_skill_forbids_the_option_that_rewrites_a_capsule(name: str) -> None:
    text = skill_text(name)
    assert "Never add `--write` to `nova validate`" in text


def test_a_missing_part_is_reported() -> None:
    assert part_problems("**Recorded evidence** and **Derived inference** only") == [
        "missing the 'Unknown or unsupported' part"
    ]


def test_the_debug_error_table_names_exactly_the_servers_codes() -> None:
    text = skill_text("novafabric-debug")
    table = _section_rows(text, "| `error.code` |")
    named = {code for cell in table for code in re.findall(r"`([a-z_]+)`", cell)}
    server = set(ERROR_CODES) | {CALL_TIMEOUT, SERVER_BUSY, RESPONSE_TOO_LARGE, TOOL_INTERNAL_ERROR}
    assert named == server


def _section_rows(text: str, header: str) -> list[str]:
    """The first cell of each row of the table that starts with *header*."""
    rows: list[str] = []
    lines = text[text.index(header) :].splitlines()[2:]
    for line in lines:
        line = line.strip()
        if not line.startswith("|"):
            break
        rows.append(line.strip("|").split("|")[0])
    return rows


# -- the plugin README describes the audit and debug skills the way they are ------

README = REPO / "integrations" / "claude-plugin" / "README.md"


def readme_problems(text: str) -> list[str]:
    """Where the README leaves out or misstates the audit and debug skills (#247)."""
    problems: list[str] = []
    for skill_dir in sorted(p.name for p in SKILLS.iterdir() if p.is_dir()):
        if f"`{skill_dir}`" not in text:
            problems.append(f"the README does not list the skill {skill_dir!r}")
    if "## Using it to audit and debug" not in text:
        return [*problems, "the README has no section on the audit and debug skills"]
    section = text.split("## Using it to audit and debug", 1)[1].split("\n## ", 1)[0]
    for tool in _TOOL_NAMES:
        if f"`{tool}`" not in section:
            problems.append(f"the audit section does not name the tool {tool!r}")
    for tool in re.findall(r"mcp__[A-Za-z0-9-]+__([a-z_]+)", text):
        if tool not in _TOOL_NAMES:
            problems.append(f"the README names an unknown MCP tool {tool!r}")
    for phrase in ("read-only", "Experimental", "Recorded evidence", "Derived inference"):
        if phrase not in section:
            problems.append(f"the audit section does not say {phrase!r}")
    if "unsupported" not in section.lower():
        problems.append("the audit section does not name the unsupported operations")
    return problems


def test_the_readme_describes_the_audit_and_debug_skills() -> None:
    assert readme_problems(README.read_text(encoding="utf-8")) == []


def test_the_readme_no_longer_says_only_two_skills_or_cli_only() -> None:
    text = README.read_text(encoding="utf-8")
    assert "only run the `nova` CLI" not in text


def test_a_readme_that_omits_a_skill_or_tool_is_reported() -> None:
    good = README.read_text(encoding="utf-8")
    assert readme_problems(good.replace("`novafabric-debug`", "`x`")) != []
    assert readme_problems(good.replace("`diff_capsules`", "`x`")) != []
    assert readme_problems(good.replace("## Using it to audit and debug", "## Other")) == [
        "the README has no section on the audit and debug skills"
    ]


def test_the_readme_records_the_trigger_run_including_what_did_not_trigger() -> None:
    """A recorded manual session: the page is checked, Claude Code itself is not needed."""
    flat = " ".join(README.read_text(encoding="utf-8").split())
    for needle in (
        "Claude Code 2.1.352",
        "novafabric 0.113.0",
        "`--plugin-dir`",
        '"why won\'t this capsule verify: <name>" | invoked no skill',
        "in a new session",
        '"why won\'t this capsule verify" | invoked `novafabric-debug`',
        '"instrument my agent with NovaFabric" | invoked `novafabric-instrument`',
        '"deploy NovaFabric" | invoked `novafabric-deploy`',
        "were not tried",
        "Not exercised",
        "novafabric 0.3.1",
        "Skills (4)",
    ):
        assert needle in flat, needle
    assert "Skills (2)" not in flat
