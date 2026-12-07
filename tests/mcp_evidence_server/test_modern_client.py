"""The evidence server driven by the official MCP Python SDK 2.x client (issue #244).

SDK 2.x is the first line that speaks MCP 2026-07-28. The project environment
holds 1.x, so the client runs under its own interpreter, locked by hash in
``.github/tools/mcp-client``, and talks to the server under test over stdio.

It runs only when ``NOVA_MCP_MODERN_CLIENT_PYTHON`` names that interpreter. CI's
``golden-capsule`` job sets it, takes the server from the built wheel, and fails
on any skip. No network, no LLM, no API key.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from .conftest import snapshot

CLIENT_PYTHON = os.environ.get("NOVA_MCP_MODERN_CLIENT_PYTHON", "")

pytestmark = pytest.mark.skipif(
    not CLIENT_PYTHON,
    reason="set NOVA_MCP_MODERN_CLIENT_PYTHON to an interpreter with mcp 2.x (CI does)",
)

#: Run by the client interpreter. ``mode="auto"`` probes ``server/discover`` and
#: falls back to ``initialize``; ``"legacy"`` goes straight to ``initialize``.
_CLIENT = """
import asyncio, json, sys
from mcp import Client, StdioServerParameters

server_python, scope, env = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])


async def session(mode):
    params = StdioServerParameters(
        command=server_python,
        args=["-m", "novafabric.mcp.evidence_server", "--scope", scope],
        env=env,
    )
    async with Client(params, mode=mode) as client:
        tools = await client.list_tools()
        verified = await client.call_tool("verify_capsule", {"capsule": "signed"})
        refused = await client.call_tool("verify_capsule", {"capsule": "../signed"})
        return {
            "version": client.protocol_version,
            "tools": [tool.name for tool in tools.tools],
            "valid": verified.structured_content["valid"],
            "refused": [refused.is_error, refused.structured_content["error"]["code"]],
        }


async def main():
    return {mode: await session(mode) for mode in ("auto", "legacy")}


print(json.dumps(asyncio.run(asyncio.wait_for(main(), 90))))
"""


@pytest.mark.timeout(180)
def test_the_official_2x_client_negotiates_both_eras(
    tmp_path: Path, runs: Path, sealed: Callable[[Path, str], Path]
) -> None:
    sealed(runs, "signed")
    before = snapshot(runs)
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "NOVAFABRIC_HOME": str(home / ".novafabric"),
        "NOVAFABRIC_AUDIT_LOG_PATH": str(home / "audit.jsonl"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if "PYTHONPATH" in os.environ:
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    script = tmp_path / "client.py"
    script.write_text(_CLIENT, encoding="utf-8")

    proc = subprocess.run(
        [CLIENT_PYTHON, "-I", str(script), sys.executable, str(runs), json.dumps(env)],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=150,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-4000:]
    out: dict[str, dict[str, Any]] = json.loads(proc.stdout)

    assert out["auto"]["version"] == "2026-07-28"
    assert out["legacy"]["version"] == "2025-11-25"
    for session in out.values():
        assert len(session["tools"]) == 5
        assert session["valid"] is True
        assert session["refused"] == [True, "invalid_argument"]
    assert snapshot(runs) == before
