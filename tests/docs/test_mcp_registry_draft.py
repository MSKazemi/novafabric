"""The MCP Registry metadata draft says only what the code and the package can back (#248).

``integrations/mcp-registry/server.json`` is a draft for a manual, owner-made submission to the
MCP Registry. Nothing publishes it. These tests keep it from drifting away from what a registry
client would actually install and start:

- the version is the package version, so the release that bumps one bumps the other;
- the name is ``io.github.<owner>/novafabric``, where ``<owner>`` is the owner of the repository
  the package metadata names. The registry matches that prefix case-sensitively against the
  publisher's GitHub login;
- the launch (``mcp serve`` plus named options) is the CLI's, with ``--scope`` required and never
  given a default;
- the README carries the ``mcp-name:`` ownership marker the registry looks for in the PyPI
  description, and the marker survives the build hook that rewrites that description.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from typer.testing import CliRunner

REPO = Path(__file__).resolve().parents[2]
DRAFT = REPO / "integrations" / "mcp-registry" / "server.json"
SCHEMA_URL = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"


def _draft() -> dict[str, Any]:
    data = json.loads(DRAFT.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _project() -> dict[str, Any]:
    return tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def _package() -> dict[str, Any]:
    packages = _draft()["packages"]
    assert len(packages) == 1, "one package: the novafabric distribution on PyPI"
    package = packages[0]
    assert isinstance(package, dict)
    return package


def _server_options() -> dict[str, argparse.Action]:
    """The evidence server's own options: `nova mcp serve` hands its arguments to this parser."""
    from novafabric.mcp import evidence_server

    parser = evidence_server._parser()
    return {
        opt: action
        for action in parser._actions
        if not isinstance(action, argparse._HelpAction)
        for opt in action.option_strings
        if opt.startswith("--")
    }


def test_the_draft_names_the_schema_it_was_checked_against() -> None:
    assert _draft()["$schema"] == SCHEMA_URL


def test_the_version_is_the_package_version() -> None:
    version = _project()["version"]
    hint = "bump integrations/mcp-registry/server.json together with pyproject.toml"
    assert _draft()["version"] == version, hint
    assert _package()["version"] == version, hint


def test_the_release_process_bumps_the_draft() -> None:
    process = (REPO / "docs" / "release-process.md").read_text(encoding="utf-8")
    bump = process[process.index("## 6. Bump version") : process.index("## 7. Commit and tag")]
    assert "integrations/mcp-registry/server.json" in bump
    commit = process[process.index("## 7. Commit and tag") : process.index("## 8.")]
    add = commit[commit.index("git add") : commit.index("git commit")]
    assert "integrations/mcp-registry/server.json" in add


def test_the_package_is_this_distribution_on_pypi_started_with_uvx() -> None:
    package = _package()
    assert package["registryType"] == "pypi"
    assert package["registryBaseUrl"] == "https://pypi.org"  # the only PyPI base the registry takes
    assert package["identifier"] == _project()["name"]
    assert package["runtimeHint"] == "uvx"
    # uvx runs the console script named like the package.
    assert _project()["scripts"][_project()["name"]] == "novafabric.cli.main:app"


def test_the_name_is_in_the_repository_owners_github_namespace() -> None:
    repository = _project()["urls"]["Repository"]
    m = re.fullmatch(r"https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+)", repository)
    assert m, repository
    owner, repo = m.groups()
    assert _draft()["name"] == f"io.github.{owner}/{repo}"
    assert _draft()["repository"] == {"url": repository, "source": "github"}


def test_the_description_fits_and_claims_no_remote_or_write() -> None:
    draft = _draft()
    assert 1 <= len(draft["description"]) <= 100
    assert 1 <= len(draft["title"]) <= 100
    assert re.search(r"\bread-only\b", draft["description"], re.IGNORECASE)
    assert not re.search(
        r"\b(write|writes|edit|delete|remote|http|cloud|hosted)\b", draft["description"], re.I
    )


def test_stdio_only_no_remote_endpoint() -> None:
    draft = _draft()
    assert "remotes" not in draft
    assert _package()["transport"] == {"type": "stdio"}


def test_the_launch_is_the_cli_s() -> None:
    from novafabric.cli.main import app

    arguments = _package()["packageArguments"]
    positional = [a["value"] for a in arguments if a["type"] == "positional"]
    assert positional == ["mcp", "serve"]
    result = CliRunner().invoke(app, [*positional, "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    named = {a["name"] for a in arguments if a["type"] == "named"}
    assert named == set(_server_options()), (named, set(_server_options()))
    for option in named:
        assert option in result.output, f"`nova mcp serve --help` does not show {option}"


def test_scope_is_required_repeatable_and_has_no_default() -> None:
    scope = next(a for a in _package()["packageArguments"] if a.get("name") == "--scope")
    assert scope["isRequired"] is True
    assert scope["isRepeated"] is True
    assert "default" not in scope and "value" not in scope
    action = _server_options()["--scope"]
    assert action.required is True
    assert isinstance(action, argparse._AppendAction)
    assert action.default is None


def test_optional_arguments_carry_the_cli_default() -> None:
    from novafabric.mcp import evidence_server

    timeout = next(a for a in _package()["packageArguments"] if a.get("name") == "--call-timeout")
    assert timeout.get("isRequired", False) is False
    assert timeout["format"] == "number"
    assert float(timeout["default"]) == float(evidence_server.DEFAULT_CALL_TIMEOUT_SECONDS)


def test_no_meta_outside_the_preserved_key() -> None:
    meta = _draft().get("_meta", {})
    assert set(meta) <= {"io.modelcontextprotocol.registry/publisher-provided"}


def _hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "pypi_readme_hook", REPO / "scripts" / "pypi_readme_hook.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _marker_names(text: str) -> list[str]:
    # The registry searches for the literal "mcp-name: " + name (one space), followed by a
    # boundary: a newline, whitespace, a tag or `-->`.
    return re.findall(r"mcp-name: ([A-Za-z0-9.-]+/[A-Za-z0-9._-]+)(?=\s|<|-->|$)", text)


def test_the_readme_carries_the_ownership_marker_once() -> None:
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert _marker_names(readme) == [_draft()["name"]]


def test_the_marker_survives_the_pypi_description_hook() -> None:
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    rewritten = _hook().rewrite_readme(readme, _project()["version"])
    assert _marker_names(rewritten) == [_draft()["name"]]


@pytest.mark.parametrize(
    "text",
    [
        "mcp-name: io.github.MSKazemi/novafabric.",  # glued to a period: no boundary
        "mcp-name:io.github.MSKazemi/novafabric",  # no space
        "mcp-name:  io.github.MSKazemi/novafabric",  # two spaces
        "mcp-name: io.github.mskazemi/novafabric",  # case only
        "mcp-name: io.github.MSKazemi/novafabricx",  # suffix only
    ],
)
def test_the_marker_check_is_not_vacuous(text: str) -> None:
    assert _marker_names(text) != ["io.github.MSKazemi/novafabric"]
