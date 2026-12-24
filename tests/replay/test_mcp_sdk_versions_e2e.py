"""MCP capture and mocked replay with both major versions of the ``mcp`` SDK.

The workload runs a real in-memory server and client under ``nova capture`` and
``nova replay``, in whichever ``mcp`` is installed: 1.x in the locked environment, 2.x in
``optional-integrations.yml``. The tool bodies append to a file, so a tool that runs
during a mocked replay is visible without trusting the replay report.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from mcp.client.session import ClientSession
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

WORKLOAD = '''
import asyncio, json, os
from contextlib import asynccontextmanager

import mcp.types as types

try:
    from mcp.server.mcpserver import MCPServer as Server
    from mcp import Client, MCPError as RpcError
    from mcp.client.session import ClientSession
except ImportError:
    from mcp.server.fastmcp import FastMCP as Server
    from mcp.shared.exceptions import McpError as RpcError
    from mcp.shared.memory import create_connected_server_and_client_session
    Client = None

server = Server("probe-server")


def side(text):
    with open(os.environ["AGENT_SIDE"], "a") as fh:
        fh.write(text + "\\n")


@server.tool()
def add(a: int, b: int) -> dict[str, int]:
    side(f"add {a} {b}")
    return {"sum": a + b}


@server.tool()
def fails() -> str:
    side("fails")
    raise ValueError("broken tool")


@asynccontextmanager
async def connect():
    """A ``ClientSession``, and what a 2.x program would rather use: its ``Client``."""
    if Client is None:
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            yield session, session
    else:
        async with Client(server) as client:
            yield client.session, client


def seen(result):
    is_error = result.isError if Client is None else result.is_error
    data = result.structuredContent if Client is None else result.structured_content
    return {"error": is_error, "text": [c.text for c in result.content], "data": data}


async def below(session, how):
    """``tools/call`` without ``call_tool``."""
    params = types.CallToolRequestParams(name="add", arguments={"a": 9, "b": 9})
    if how == "request":
        from mcp import Method
        method = Method("tools/call", types.CallToolRequestParams, types.CallToolResult)
        return await session.request(method, params)
    request = types.CallToolRequest(method="tools/call", params=params)
    if Client is None:
        request = types.ClientRequest(request)
    return await session.send_request(request, types.CallToolResult)


async def main():
    out = []
    async with connect() as (session, caller):
        for step in json.loads(os.environ["AGENT_PLAN"]):
            try:
                if step in ("send_request", "request"):
                    result = await below(session, step)
                else:
                    name, args = step
                    result = await caller.call_tool(name, args)
                out.append(seen(result))
            except RpcError as exc:
                e = exc.error
                out.append({"rpc_error": [e.code, e.message, e.data]})
            except Exception as exc:
                out.append({"raised": type(exc).__name__})
    with open(os.environ["AGENT_OUT"], "w") as fh:
        json.dump(out, fh)


asyncio.run(main())
'''

ADD = ["add", {"a": 2, "b": 3}]


class Env:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.agent = root / "agent.py"
        self.agent.write_text(WORKLOAD)
        self.side = root / "side.log"
        self.out = root / "out.json"
        self._mp = monkeypatch
        monkeypatch.setenv("AGENT_SIDE", str(self.side))
        monkeypatch.setenv("AGENT_OUT", str(self.out))

    def _finish(self) -> list[dict[str, Any]]:
        seen = json.loads(self.out.read_text())
        self.out.unlink()
        return list(seen)

    def capture(self, *plan: Any) -> tuple[Path, list[dict[str, Any]]]:
        self._mp.setenv("AGENT_PLAN", json.dumps(plan))
        runs = self.root / "runs"
        done = runner.invoke(
            app, ["capture", "--output-dir", str(runs), sys.executable, str(self.agent)]
        )
        assert done.exit_code == 0, done.output
        self.side.unlink()
        (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
        return capsule, self._finish()

    def replay(
        self, capsule: Path, *plan: Any, flags: tuple[str, ...] = ()
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        self._mp.setenv("AGENT_PLAN", json.dumps(plan))
        replays = self.root / "replays"
        runner.invoke(app, ["replay", str(capsule), "-o", str(replays), *flags])
        (replay_dir,) = replays.iterdir()
        result = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
        return result, self._finish()

    @property
    def side_effects(self) -> list[str]:
        return self.side.read_text().splitlines() if self.side.exists() else []


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path, monkeypatch)


def _records(capsule: Path) -> list[dict[str, Any]]:
    lines = (capsule / "tool-calls.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


def _kinds(result: dict[str, Any]) -> list[str]:
    return [d["kind"] for d in result["replay_contract"]["divergences"]]


def test_a_result_and_a_reported_tool_error_are_captured_and_served(env: Env) -> None:
    capsule, captured = env.capture(ADD, ["fails", {}])
    assert captured[0]["error"] is False and captured[0]["data"] == {"sum": 5}
    assert captured[1]["error"] is True
    records = _records(capsule)
    assert [(r["tool_name"], r["status"]) for r in records] == [
        ("add", "success"), ("fails", "error"),
    ]
    assert {r["tool_provider"] for r in records} == {"mcp://probe-server"}
    assert records[0]["result"]["structuredContent"] == {"sum": 5}
    assert records[1]["result"]["isError"] is True

    result, replayed = env.replay(capsule, ADD, ["fails", {}])
    assert env.side_effects == [], "a tool ran during mocked replay"
    assert replayed == captured
    assert result["status"] == "success", result
    assert result["tool_calls_mocked"] == 2


def test_a_recorded_json_rpc_error_is_the_sdk_error_again(env: Env) -> None:
    """The proxy records the server's JSON-RPC error; ``except`` must still catch it."""
    capsule, _ = env.capture(ADD)
    (record,) = _records(capsule)
    record["status"] = "error"
    record["result"] = None
    record["error"] = {"type": "JSONRPCError", "message": "no such row", "traceback_ref": None}
    record["mcp"]["response_envelope"] = {
        "jsonrpc": "2.0", "id": record["mcp"]["request_id"],
        "error": {"code": -32042, "message": "no such row", "data": {"row": 7}},
    }
    (capsule / "tool-calls.jsonl").write_text(json.dumps(record) + "\n")
    result, replayed = env.replay(capsule, ADD)
    assert env.side_effects == []
    assert replayed == [{"rpc_error": [-32042, "no such row", {"row": 7}]}]
    assert result["status"] == "success", result


def test_a_result_the_sdk_refuses_keeps_the_names_of_that_sdk(env: Env) -> None:
    capsule, captured = env.capture(ADD)
    (record,) = _records(capsule)
    # An unknown content type: ``CallToolResult`` does not validate.
    for holder in (record["result"], record["mcp"]["response_envelope"]["result"]):
        holder["content"] = [{"type": "from-the-future", "text": "x"}]
    (capsule / "tool-calls.jsonl").write_text(json.dumps(record) + "\n")
    _, replayed = env.replay(capsule, ADD)
    assert env.side_effects == []
    assert replayed == [{"error": False, "text": ["x"], "data": captured[0]["data"]}]


# ``ClientSession.request`` is in neither 1.x nor the first 2.x releases.
@pytest.mark.parametrize(
    "how", ["send_request", *(["request"] if hasattr(ClientSession, "request") else [])]
)
def test_a_call_below_call_tool_is_refused_and_never_runs(env: Env, how: str) -> None:
    capsule, _ = env.capture(ADD)
    result, replayed = env.replay(capsule, ADD, how)
    assert env.side_effects == [], "a tool ran during mocked replay"
    assert "raised" in replayed[1]
    assert "tool_call_unmatched" in _kinds(result)
    assert result["status"] == "failure"


def test_an_unmatched_call_is_refused(env: Env) -> None:
    capsule, _ = env.capture(ADD)
    result, replayed = env.replay(capsule, ["add", {"a": 2, "b": 4}])
    assert env.side_effects == []
    assert "raised" in replayed[0]
    assert result["status"] == "failure"


def test_a_permitted_live_call_runs_once_and_is_counted_once(env: Env) -> None:
    """``call_tool`` itself goes through the guarded lower method: not counted twice."""
    capsule, _ = env.capture(ADD)
    other = ["add", {"a": 1, "b": 1}]
    result, replayed = env.replay(
        capsule, ADD, other, flags=("--permissive", "--allow-unknown-mutation")
    )
    assert env.side_effects == ["add 1 1"]
    assert replayed[1]["data"] == {"sum": 2}
    assert result["tool_calls_live"] == 1


@pytest.mark.parametrize("name", ["isError", "is_error"])
def test_a_result_recorded_by_attribute_keeps_its_error_flag(name: str) -> None:
    from novafabric.capture.hooks._mcp import _serialize_response

    result = SimpleNamespace(content=[], **{name: True})
    assert _serialize_response(result) == {"content": [], "isError": True}
