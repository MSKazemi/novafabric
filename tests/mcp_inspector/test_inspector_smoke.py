"""The evidence MCP server, driven by the official MCP Inspector CLI (issue #245).

The conformance gate in ``tests/mcp_evidence_server`` speaks to the server with
hand-written JSON-RPC and with the official Python client. This file adds a
third, independent client: ``@modelcontextprotocol/inspector`` (pinned in
``.github/tools/mcp-inspector``), run as a subprocess the way a person would
run it, over stdio, against fixed fixtures.

It runs only when ``NOVA_MCP_INSPECTOR`` names the ``mcp-inspector`` launcher.
CI's ``inspector-smoke`` job sets it, runs this file with the network
unshared, fails on any skip, and uploads the transcript written to
``NOVA_MCP_INSPECTOR_LOG``. No LLM and no API key is involved.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mcp_evidence_server.conftest import PROMPT, SECRET, seal, snapshot, write_bundle, write_capsule

from novafabric.mcp.evidence_server import TOOLS

INSPECTOR = os.environ.get("NOVA_MCP_INSPECTOR", "")

pytestmark = pytest.mark.skipif(
    not INSPECTOR,
    reason="set NOVA_MCP_INSPECTOR to the mcp-inspector launcher (CI's inspector-smoke job does)",
)

#: Exit code the Inspector CLI uses when a tool call fails or the tool is unknown.
TOOL_ERROR_EXIT = 5
HOST = "build-host-7"  # the host name write_capsule records


@dataclass(frozen=True)
class Call:
    args: tuple[str, ...]
    rc: int
    out: str
    err: str

    def json(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(self.out)
        return data

    def structured(self) -> dict[str, Any]:
        data: dict[str, Any] = self.json()["structuredContent"]
        return data


@dataclass(frozen=True)
class Session:
    root: Path
    scope: Path
    home: Path
    calls: list[Call]

    def inspect(self, *args: str) -> Call:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_DATA_HOME": str(self.home / ".local" / "share"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "NO_COLOR": "1",
        }
        proc = subprocess.run(
            [
                INSPECTOR,
                "--cli",
                *args,
                "--",
                sys.executable,
                "-m",
                "novafabric.cli.main",
                "mcp",
                "serve",
                "--scope",
                str(self.scope),
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
            check=False,
        )
        call = Call(tuple(args), proc.returncode, proc.stdout, proc.stderr)
        self.calls.append(call)
        return call

    def tool(self, name: str, **arguments: str) -> Call:
        pairs = [f"{key}={value}" for key, value in arguments.items()]
        extra = ["--tool-arg", *pairs] if pairs else []
        return self.inspect("--method", "tools/call", "--tool-name", name, *extra)

    def canaries(self) -> list[str]:
        """Content and paths no output may carry: the fixture root covers scope, home and seal work."""
        return [PROMPT, SECRET, HOST, str(self.root), sys.prefix]


@pytest.fixture(scope="module")
def session(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Session]:
    root = tmp_path_factory.mktemp("inspector")
    scope = root / "scope"
    scope.mkdir()
    home = root / "home"
    home.mkdir()
    write_capsule(scope, "plain")
    for name in ("sealed", "tampered"):
        seal(write_capsule(scope, name), root / "seal-work")
    write_bundle(scope, root / "bundle-work")
    with (scope / "tampered" / "model-calls.jsonl").open("a") as fh:
        fh.write(json.dumps({"messages": [{"content": PROMPT}]}) + "\n")
    before = snapshot(scope)
    s = Session(root, scope, home, [])
    yield s
    _write_transcript(s)  # first, so a failing check below still leaves the evidence
    assert snapshot(scope) == before, "an Inspector session changed the capsule tree"
    called = {
        call.args[call.args.index("--tool-name") + 1]
        for call in s.calls
        if "--tool-name" in call.args and call.rc == 0
    }
    missing = {t["name"] for t in TOOLS} - called
    assert not missing, f"advertised tools never called through the Inspector: {sorted(missing)}"


def _write_transcript(s: Session) -> None:
    """Write every call to ``NOVA_MCP_INSPECTOR_LOG``, paths replaced, canary-free."""
    target = os.environ.get("NOVA_MCP_INSPECTOR_LOG")
    if not target:
        return
    lines = []
    for call in s.calls:
        record = {"args": list(call.args), "exit": call.rc, "stdout": call.out, "stderr": call.err}
        text = json.dumps(record, sort_keys=True)
        text = text.replace(str(s.root), "<root>").replace(sys.prefix, "<python>")
        lines.append(text)
    body = "\n".join(lines) + "\n"
    for canary in (PROMPT, SECRET, HOST):
        assert canary not in body, f"transcript would carry {canary!r}"
    Path(target).write_text(body)


def _clean(s: Session, call: Call) -> None:
    for canary in s.canaries():
        assert canary not in call.out, f"{call.args}: stdout carries {canary!r}"
        assert canary not in call.err, f"{call.args}: stderr carries {canary!r}"


def test_tools_list_is_exactly_what_the_server_implements(session: Session) -> None:
    call = session.inspect("--method", "tools/list")
    assert call.rc == 0, call.err
    listed = call.json()["tools"]
    assert [t["name"] for t in listed] == [t["name"] for t in TOOLS]
    for got, want in zip(listed, TOOLS, strict=True):
        assert got["inputSchema"] == want["inputSchema"], got["name"]
        assert got["annotations"]["readOnlyHint"] is True, got["name"]
        assert got["annotations"]["destructiveHint"] is False, got["name"]
    _clean(session, call)


def test_tool_schemas_pass_the_inspector_strict_portability_check(session: Session) -> None:
    call = session.inspect("--method", "tools/list", "--strict")
    assert call.rc == 0, call.err
    _clean(session, call)


def test_list_capsules_sees_the_fixtures(session: Session) -> None:
    call = session.tool("list_capsules")
    assert call.rc == 0, call.err
    found = {c["capsule"]: c["sealed"] for c in call.structured()["capsules"]}
    assert found == {"plain": False, "sealed": True, "tampered": True}
    _clean(session, call)


def test_summary_withholds_prompt_secret_host_and_paths(session: Session) -> None:
    call = session.tool("get_capsule_summary", capsule="plain")
    assert call.rc == 0, call.err
    summary = call.structured()
    assert summary["fields"]["run_id"] == "plain"
    assert {"command", "host", "working_directory"} <= set(summary["withheld_fields"])
    _clean(session, call)


@pytest.mark.parametrize(
    ("capsule", "valid", "error"),
    [
        ("sealed", True, None),
        ("tampered", False, "modified after sealing"),
        ("plain", False, "not sealed"),
    ],
)
def test_verify_capsule_reports_what_the_seal_shows(
    session: Session, capsule: str, valid: bool, error: str | None
) -> None:
    call = session.tool("verify_capsule", capsule=capsule)
    assert call.rc == 0, call.err
    result = call.structured()
    assert result["valid"] is valid
    errors = " ".join(result.get("errors", []))
    if error is None:
        assert errors == ""
    else:
        assert error in errors
    _clean(session, call)


def test_verify_bundle_answers(session: Session) -> None:
    call = session.tool("verify_bundle", bundle="run.zip")
    assert call.rc == 0, call.err
    assert call.structured()["valid"] is True
    _clean(session, call)


def test_diff_and_lineage_answer(session: Session) -> None:
    diff = session.tool("diff_capsules", capsule_a="plain", capsule_b="sealed")
    assert diff.rc == 0, diff.err
    assert diff.json()["isError"] is False
    lineage = session.tool("get_capsule_lineage", capsule="plain")
    assert lineage.rc == 0, lineage.err
    assert lineage.json()["isError"] is False
    _clean(session, diff)
    _clean(session, lineage)


def test_replay_support_answers_without_executing(session: Session) -> None:
    call = session.tool("replay_support", capsule="plain")
    assert call.rc == 0, call.err
    result = call.structured()
    assert result["capsule"] == "plain"
    assert result["executed"] is False
    assert result["modes"]
    _clean(session, call)


@pytest.mark.parametrize(
    ("capsule", "code"),
    [("../etc", "invalid_argument"), ("missing", "capsule_not_found")],
)
def test_refusals_are_tool_errors_with_a_code(session: Session, capsule: str, code: str) -> None:
    call = session.tool("get_capsule_summary", capsule=capsule)
    assert call.rc == TOOL_ERROR_EXIT
    assert call.json()["isError"] is True
    assert call.structured()["error"]["code"] == code
    _clean(session, call)
