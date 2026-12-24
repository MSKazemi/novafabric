"""The MCP client guides say only what the evidence server's code backs (#248).

``docs/integrations/mcp-client-setup.md``, ``mcp-evidence-server.md`` and the registry checklist
name tools, options and a usage line. These tests read those pages against the server's own
``TOOLS`` list and argument parser, so a tool added, renamed or removed, or an option changed,
fails here until the pages say so:

- the tool tables list exactly the tools the server serves, and the word for their count is right;
- every tool name in backticks in the three pages is a real tool;
- the usage line quoted for the module form is the parser's;
- the guide's SDK client script calls only real tools, with arguments their schema declares;
- the ``args`` of every JSON client config in the guide are accepted by the server's parser;
- every client section is labelled verified or not verified (docs honesty);
- the ``novafabric>=X`` install floor is not above the current version, and X's changelog entry
  is the one that introduced the server.

Nothing here starts a client or reaches the network.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

from novafabric.mcp import evidence_server
from novafabric.mcp.evidence_server import TOOLS

REPO = Path(__file__).resolve().parents[2]
DOCS = REPO / "docs" / "integrations"
GUIDE = DOCS / "mcp-client-setup.md"
REFERENCE = DOCS / "mcp-evidence-server.md"
CHECKLIST = DOCS / "mcp-registry-checklist.md"

_NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven"}
_TOOL_NAME = re.compile(
    r"`((?:list|get|diff|verify)_capsule\w*|verify_bundle|replay_support)`"
)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _tools() -> dict[str, dict[str, Any]]:
    return {tool["name"]: tool for tool in TOOLS}


def _section(text: str, heading: str) -> str:
    """The text from ``heading`` up to the next heading of the same or a higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    start = text.index(heading)
    rest = text[start + len(heading) :]
    m = re.search(rf"^#{{1,{level}}} ", rest, re.MULTILINE)
    return heading + (rest[: m.start()] if m else rest)


def _table_tools(section: str) -> list[str]:
    """The tool names in the first column of the first markdown table: ``| `name` | ...``.

    A later table in the section lists something else, such as the values of one field.
    """
    table = re.search(r"(?:^\|.*(?:\n|\Z))+", section, re.MULTILINE)
    return re.findall(r"^\| `([a-z_]+)` \|", table[0] if table else "", re.MULTILINE)


def _project_version() -> tuple[int, ...]:
    version = tomllib.loads(_text(REPO / "pyproject.toml"))["project"]["version"]
    return tuple(int(part) for part in version.split("."))


@pytest.mark.parametrize(
    ("path", "heading"),
    [
        (GUIDE, "## What the server exposes, and what it never does"),
        (REFERENCE, "## Tools"),
    ],
)
def test_the_tool_table_lists_exactly_the_servers_tools(path: Path, heading: str) -> None:
    listed = _table_tools(_section(_text(path), heading))
    assert listed == list(_tools()), f"{path.name}: {listed} != {list(_tools())}"


def test_the_table_reader_is_not_vacuous() -> None:
    assert _table_tools("| `a_b` | x |\n| `c` | y |\nnot a row") == ["a_b", "c"]
    assert _table_tools("| T |\n|---|\n| `a` | x |\n\ntext\n\n| `status` | y |\n") == ["a"]
    assert _table_tools("no table here") == []


@pytest.mark.parametrize("path", [GUIDE, REFERENCE, CHECKLIST])
def test_every_tool_named_in_the_pages_is_a_tool(path: Path) -> None:
    named = set(_TOOL_NAME.findall(_text(path)))
    assert named, f"{path.name} names no tool"
    assert named <= set(_tools()), f"{path.name} names {sorted(named - set(_tools()))}"


@pytest.mark.parametrize("path", [GUIDE, REFERENCE])
def test_the_pages_name_every_tool(path: Path) -> None:
    named = set(_TOOL_NAME.findall(_text(path)))
    assert named == set(_tools()), f"{path.name} never mentions {sorted(set(_tools()) - named)}"


def test_the_count_word_matches_the_number_of_tools() -> None:
    word = _NUMBER_WORDS[len(TOOLS)]
    for path in (GUIDE, REFERENCE):
        section = _text(path)
        assert re.search(rf"\b{word} tools\b", section), f"{path.name} never says '{word} tools'"
        wrong = [w for n, w in _NUMBER_WORDS.items() if n != len(TOOLS)]
        # Counts of OLDER releases are allowed only next to a release number ("v0.110.0 has three").
        for line in section.splitlines():
            for other in wrong:
                if re.search(rf"\b(?:exposes|serves|has) {other} tools\b", line):
                    assert re.search(r"v0\.1[01]\d\.\d", line), f"{path.name}: {line[:100]}"


def test_every_tool_is_declared_read_only_as_the_pages_say() -> None:
    for text in (_text(GUIDE), _text(REFERENCE)):
        assert "`readOnlyHint: true`" in text
    for name, tool in _tools().items():
        assert tool["annotations"]["readOnlyHint"] is True, name
        assert tool["annotations"]["destructiveHint"] is False, name
        assert tool["annotations"]["openWorldHint"] is False, name


def test_the_module_usage_line_quoted_in_the_guide_is_the_parsers() -> None:
    usage = evidence_server._parser().format_usage()
    flat = " ".join(usage.split())
    assert flat.startswith("usage: python -m novafabric.mcp.evidence_server [-h] --scope DIR")
    quoted = re.search(r"`(usage: python -m novafabric\.mcp\.evidence_server [^`]*)`", _text(GUIDE))
    assert quoted, "the guide no longer quotes the module usage line"
    assert quoted.group(1) == flat, (quoted.group(1), flat)


def _python_blocks(text: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", text, re.DOTALL)


def _sdk_calls(source: str) -> list[tuple[str, set[str]]]:
    """(tool, argument names) for each ``call_tool("name", {literal dict})`` in ``source``."""
    calls: list[tuple[str, set[str]]] = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "call_tool"):
            continue
        name, args = node.args[0], node.args[1]
        assert isinstance(name, ast.Constant) and isinstance(name.value, str)
        assert isinstance(args, ast.Dict), "arguments must be a literal dict to be checkable"
        keys = {
            k.value for k in args.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)
        }
        calls.append((name.value, keys))
    return calls


def test_the_sdk_client_script_calls_every_tool_with_declared_arguments() -> None:
    blocks = [b for b in _python_blocks(_text(GUIDE)) if "stdio_client" in b]
    assert len(blocks) == 1
    calls = _sdk_calls(blocks[0])
    tools = _tools()
    assert {name for name, _ in calls} == set(tools), "the script must exercise every tool"
    for name, keys in calls:
        schema = tools[name]["inputSchema"]
        assert keys <= set(schema.get("properties", {})), (name, keys)
        assert set(schema.get("required", [])) <= keys, (name, keys)
    # The script starts the server the way the guide's module form does.
    assert '"novafabric.mcp.evidence_server"' in blocks[0]
    assert importlib.util.find_spec("novafabric.mcp.evidence_server") is not None


def test_the_guide_bounds_the_sdk_version_its_client_script_needs() -> None:
    """SDK 2.x renamed the result attributes to snake case; the script reads the 1.x names."""
    text = _text(GUIDE)
    (script,) = [b for b in _python_blocks(text) if "stdio_client" in b]
    assert "init.protocolVersion" in script and "structuredContent" in script
    assert 'pip install "mcp>=1.30,<2"' in text


def test_the_sdk_call_reader_is_not_vacuous() -> None:
    wrong = 's.call_tool("diff_capsules", {"capsule": "x"})'
    ((name, keys),) = _sdk_calls(wrong)
    schema = _tools()[name]["inputSchema"]
    assert not keys <= set(schema.get("properties", {})), (
        "`capsule` is no argument of diff_capsules"
    )
    assert not set(schema.get("required", [])) <= keys


def _json_configs(text: str) -> list[dict[str, Any]]:
    configs = []
    for block in re.findall(r"```json\n(.*?)```", text, re.DOTALL):
        data = json.loads(block)
        if "mcpServers" in data:
            configs.append(data)
    return configs


def test_every_json_client_config_starts_the_server_with_accepted_arguments() -> None:
    configs = _json_configs(_text(GUIDE))
    assert len(configs) == 2, "the Claude Code and Claude Desktop examples"
    parser = evidence_server._parser()
    for config in configs:
        for entry in config["mcpServers"].values():
            args = list(entry["args"])
            if args[:2] == ["mcp", "serve"]:
                assert entry["command"].endswith("/nova")
                args = args[2:]
            else:
                assert args[:2] == ["-m", "novafabric.mcp.evidence_server"]
                assert entry["command"].endswith("/python")
                args = args[2:]
            namespace = parser.parse_args(args)  # exits (SystemExit) on an option it refuses
            assert namespace.scope == ["/abs/path/to/capsules"]


@pytest.mark.parametrize(
    "heading",
    ["## Claude Code", "## Claude Desktop", "## Cursor", "## VS Code"],
)
def test_every_client_section_says_whether_it_was_verified(heading: str) -> None:
    section = _section(_text(GUIDE), heading)
    assert re.search(r"\*\*(Verified|Not verified)", section), heading


def test_the_install_floor_is_the_release_that_introduced_the_server() -> None:
    floors = set(re.findall(r"novafabric>=(\d+\.\d+\.\d+)", _text(GUIDE) + _text(CHECKLIST)))
    assert floors == {"0.110.0"}, floors
    floor = tuple(int(p) for p in next(iter(floors)).split("."))
    assert floor <= _project_version()
    changelog = _text(REPO / "CHANGELOG.md")
    entry = _section(changelog, "## [0.110.0]")
    assert "MCP evidence server" in entry
    # The release before it has neither the server nor the launcher.
    before = _section(changelog, "## [0.109.0]")
    assert "MCP evidence server" not in before
    assert "nova mcp serve" not in before


def test_the_claude_code_tool_call_record_says_what_ran_and_what_did_not() -> None:
    """A recorded manual run: the page is checked, Claude Code itself is not needed."""
    flat = " ".join(_section(_text(GUIDE), "## Claude Code").split())
    assert "**Verified: calls the five tools** (Claude Code 2.1.352, 2026-12-18" in flat
    for tool in TOOLS:
        assert f"`{tool['name']}`" in flat, tool["name"]
    for needle in (
        "novafabric 0.113.0 installed from PyPI",
        "`--strict-mcp-config`",
        "headless",
        "Not exercised by this run",
        "`claude mcp add`",
    ):
        assert needle in flat, needle
    assert "**planned**" not in _text(GUIDE).split("## Claude Desktop")[0]
