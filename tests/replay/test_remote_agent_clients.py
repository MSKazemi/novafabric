"""A process a replay re-ran cannot reach a remote agent through these SDKs."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from novafabric.replay import _deployed_agent
from novafabric.replay._errors import ReplayUnsupportedSurfaceError


@pytest.fixture
def events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "events.jsonl"
    monkeypatch.setenv("NOVAFABRIC_REPLAY_EVENTS_PATH", str(log))
    return log


def _surfaces(log: Path) -> list[tuple[str, str]]:
    lines = map(json.loads, log.read_text().splitlines())
    return [(e["provider"], e["surface"]) for e in lines if e.get("kind") == "unsupported_surface"]


def test_both_clients_are_patched_when_the_workload_imports_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hooked: list[str] = []
    monkeypatch.setattr(
        "novafabric.capture.hooks._deferred.register_post_import_hook",
        lambda name, _callback: hooked.append(name),
    )

    _deployed_agent.block_remote_agent_clients()

    assert hooked == ["a2a.client.base_client", "langgraph.pregel.remote"]


def test_a_plain_a2a_client_sends_nothing(events: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base_client = pytest.importorskip("a2a.client.base_client")
    from a2a.client import ClientConfig
    from a2a.types.a2a_pb2 import AgentCapabilities, AgentCard, SendMessageRequest

    client_class = base_client.BaseClient
    monkeypatch.setattr(client_class, "_intercept_before", client_class._intercept_before)
    _deployed_agent._block_a2a_client(base_client)
    transport = MagicMock()
    card = AgentCard(name="remote", capabilities=AgentCapabilities(streaming=False))
    client = client_class(card, ClientConfig(streaming=False), transport, [])

    async def call() -> None:
        async for _ in client.send_message(SendMessageRequest()):
            pass

    with pytest.raises(ReplayUnsupportedSurfaceError):
        asyncio.run(call())

    assert transport.method_calls == []
    assert _surfaces(events) == [("a2a", "A2A send_message")]


def test_a_client_without_the_interceptor_step_cannot_be_made(events: Path) -> None:
    client_class = type("BaseClient", (), {})
    _deployed_agent._block_a2a_client(SimpleNamespace(BaseClient=client_class))

    with pytest.raises(ReplayUnsupportedSurfaceError):
        client_class()


def test_a_remote_graph_sends_nothing(events: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    remote = pytest.importorskip("langgraph.pregel.remote")
    for name in ("_validate_client", "_validate_sync_client"):
        monkeypatch.setattr(remote.RemoteGraph, name, getattr(remote.RemoteGraph, name))
    _deployed_agent._block_remote_graph(remote)
    sync_client = MagicMock()
    graph = remote.RemoteGraph("agent", sync_client=sync_client)

    with pytest.raises(ReplayUnsupportedSurfaceError):
        graph.invoke({})
    with pytest.raises(ReplayUnsupportedSurfaceError):
        graph.get_state({"configurable": {"thread_id": "t1"}})

    assert sync_client.method_calls == []
    assert _surfaces(events) == [("langgraph", "RemoteGraph")] * 2


def test_the_replay_loader_installs_the_refusal(tmp_path: Path) -> None:
    pytest.importorskip("a2a.client.base_client")
    queue = tmp_path / "model_queue.json"
    queue.write_text("[]")
    script = (
        "from novafabric.replay._dispatcher import install_from_env\n"
        "install_from_env()\n"
        "from a2a.client.base_client import BaseClient\n"
        "print(BaseClient._intercept_before.__module__)\n"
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

    assert done.stdout.strip().splitlines()[-1] == "novafabric.replay._deployed_agent"


def test_the_clients_are_blocked_when_the_rest_of_the_install_fails(
    events: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.replay import _dispatcher

    queue = tmp_path / "queue.json"
    queue.write_text("not json")
    monkeypatch.setenv("NOVAFABRIC_REPLAY_QUEUE_PATH", str(queue))
    monkeypatch.setenv("NOVAFABRIC_REPLAY_DIVERGENCE_POLICY", "warn")
    blocked: list[bool] = []
    monkeypatch.setattr(_dispatcher, "block_remote_agent_clients", lambda: blocked.append(True))

    _dispatcher.install_from_env()

    assert blocked == [True]
    assert "install_failed" in events.read_text()
