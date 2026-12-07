"""The MCP Inspector smoke (issue #245) stays pinned, offline and impossible to skip.

``tests/mcp_inspector`` skips itself unless ``NOVA_MCP_INSPECTOR`` is set, so
the CI job that sets it is the only place it runs. These checks keep that job
honest: one exact Inspector version, locked; the run in a network namespace;
and a skipped test failing the step rather than passing a smaller smoke.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / ".github" / "tools" / "mcp-inspector"
WORKFLOW = ROOT / ".github" / "workflows" / "mcp-conformance.yml"
PACKAGE = "@modelcontextprotocol/inspector"


def _job() -> dict[str, Any]:
    job: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text())["jobs"]["inspector-smoke"]
    return job


def _step(name_prefix: str) -> dict[str, Any]:
    for step in _job()["steps"]:
        if str(step.get("name", "")).startswith(name_prefix):
            return dict(step)
    raise AssertionError(f"no step named {name_prefix!r}")


def test_the_inspector_is_pinned_exactly_and_locked() -> None:
    manifest = json.loads((TOOL / "package.json").read_text())
    assert manifest["private"] is True
    assert "scripts" not in manifest
    assert list(manifest["dependencies"]) == [PACKAGE]
    pin = manifest["dependencies"][PACKAGE]
    assert pin[0].isdigit() and all(part.isdigit() for part in pin.split(".")), pin
    lock = json.loads((TOOL / "package-lock.json").read_text())
    assert lock["packages"][f"node_modules/{PACKAGE}"]["version"] == pin
    assert lock["packages"][""]["dependencies"] == {PACKAGE: pin}


def test_the_job_installs_the_locked_tree_and_checks_the_version() -> None:
    pin = json.loads((TOOL / "package.json").read_text())["dependencies"][PACKAGE]
    step = _step("Install the pinned MCP Inspector")
    assert step["working-directory"] == ".github/tools/mcp-inspector"
    assert "npm ci --ignore-scripts" in step["run"]
    assert f'= "{pin}"' in step["run"], "the version check must match the pin"


def test_the_smoke_runs_offline_and_fails_on_a_skip() -> None:
    run = _step("Inspector smoke")["run"]
    assert "set -o pipefail" in run
    assert run.count("sudo unshare --net") == 2, "one negative check, one smoke run"
    assert "errno.ENETUNREACH" in run, "the negative check must prove the cause, not any failure"
    assert "setpriv --reuid" in run, "pytest must not run as root"
    assert "env -i" in run, "no runner secret or key reaches the smoke"
    assert 'NOVA_MCP_INSPECTOR="$INSPECTOR"' in run
    assert "tests/mcp_inspector" in run
    assert "(skipped|xfailed|xpassed)" in run
    assert "exit 1" in run


def test_the_workflow_runs_when_the_smoke_or_its_pin_changes() -> None:
    triggers = yaml.safe_load(WORKFLOW.read_text())[True]  # YAML 1.1 reads `on:` as True
    for event in ("push", "pull_request"):
        paths = triggers[event]["paths"]
        for path in (
            "src/novafabric/mcp/**",
            "src/novafabric/cli/mcp_.py",
            "src/novafabric/trust/novaseal/**",
            "tests/mcp_evidence_server/**",
            "tests/mcp_inspector/**",
            ".github/tools/mcp-inspector/**",
        ):
            assert path in paths, (event, path)
