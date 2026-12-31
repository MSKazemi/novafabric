"""A re-run names what it reached that replay neither serves nor refuses."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from novafabric.cli.replay import _print_live_reach, console
from novafabric.replay import _live_reach
from novafabric.replay._contract import summarize


def _hooks(monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], MagicMock]:
    hooked: dict[str, Any] = {}
    monkeypatch.setattr(
        "novafabric.capture.hooks._deferred.register_post_import_hook",
        hooked.__setitem__,
    )
    events = MagicMock()
    _live_reach.observe_live_reach(events)
    return hooked, events


def _named(events: MagicMock) -> list[str]:
    return [c.kwargs["what"] for c in events.emit.call_args_list]


def test_an_mcp_read_is_named_once_and_still_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    hooked, events = _hooks(monkeypatch)

    class Session:
        async def read_resource(self, uri: str) -> str:
            return f"read {uri}"

    hooked["mcp.client.session"](SimpleNamespace(ClientSession=Session))

    assert asyncio.run(Session().read_resource("a")) == "read a"
    assert asyncio.run(Session().read_resource("b")) == "read b"
    assert _named(events) == ["MCP read_resource"]


def test_ray_submissions_and_remote_executors_are_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hooked, events = _hooks(monkeypatch)

    class RemoteFunction:
        def _remote(self) -> str:
            return "ref"

    class RemotePythonExecutor:
        def __init__(self) -> None:
            self.ready = True

    class E2BExecutor(RemotePythonExecutor):
        pass

    hooked["ray.remote_function"](SimpleNamespace(RemoteFunction=RemoteFunction))
    hooked["smolagents.remote_executors"](
        SimpleNamespace(RemotePythonExecutor=RemotePythonExecutor)
    )

    assert RemoteFunction()._remote() == "ref"
    assert E2BExecutor().ready
    assert _named(events) == [
        "Ray task submission", "smolagents remote code executor (E2BExecutor)",
    ]


def test_every_listed_mcp_request_exists_in_the_installed_sdk() -> None:
    session = pytest.importorskip("mcp.client.session")

    missing = [m for m in _live_reach._MCP_METHODS if not hasattr(session.ClientSession, m)]

    assert missing == []


def test_the_contract_lists_what_was_reached() -> None:
    def contract(events: list[dict[str, Any]]) -> dict[str, Any]:
        return summarize(
            [], [], events, divergence_policy="fail", substitute_tools=True
        ).as_dict()

    reached = [{"event": "live_reach", "what": "MCP get_prompt", "pid": 1}] * 2

    assert contract(reached)["live_reach"] == ["MCP get_prompt"]
    assert "live_reach" not in contract([])


def test_the_command_line_names_what_was_reached() -> None:
    with console.capture() as printed:
        _print_live_reach(["MCP get_prompt", "Ray job submission"])

    said = " ".join(printed.get().split())
    assert "[LIVE] reached by the re-run" in said
    assert "MCP get_prompt, Ray job submission" in said


def test_the_replay_loader_installs_the_observer(tmp_path: Path) -> None:
    pytest.importorskip("mcp.client.session")
    queue = tmp_path / "model_queue.json"
    queue.write_text("[]")
    script = (
        "from novafabric.replay._dispatcher import install_from_env\n"
        "install_from_env()\n"
        "from mcp.client.session import ClientSession\n"
        "print(ClientSession.read_resource.__code__.co_name)\n"
    )
    env = {
        **os.environ,
        "NOVAFABRIC_HOME": str(tmp_path / "home"),
        "NOVAFABRIC_REPLAY_MODE": "mocked",
        "NOVAFABRIC_REPLAY_QUEUE_PATH": str(queue),
        "NOVAFABRIC_REPLAY_EVENTS_PATH": str(tmp_path / "events.jsonl"),
    }

    done = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, check=True,
        timeout=120,
    )

    assert done.stdout.strip().splitlines()[-1] == "noting_async"
