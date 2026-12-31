"""A replay does not call a remote agent through the clients named here.

A call to a deployed agent runs the agent, with whatever its tools change, and
mocked replay holds no answer for it: the wire hooks serve model calls, not the
agent services. So a capsule recorded from such a call is not re-run
(:func:`deployed_agent_adapter`), a wrapped client refuses the call in a process
that a replay did re-run (:func:`refuse_deployed_agent_call`), and that process's
A2A clients and LangGraph ``RemoteGraph`` refuse whether or not they are wrapped
(:func:`block_remote_agent_clients`), for example in the script of a
``nova capture`` capsule.
"""
from __future__ import annotations

import os
from typing import Any

from novafabric.replay._errors import ReplayUnsupportedSurfaceError

#: ``framework`` of the adapters whose one call invokes a deployed agent: the
#: Agent-to-Agent client, Bedrock Agents Classic and Bedrock AgentCore.
_DEPLOYED_AGENT_ADAPTERS: tuple[str, ...] = (
    "a2a",
    "bedrock-agentcore",
    "bedrock-agentcore-runtime",
)


def deployed_agent_adapter(manifest: dict[str, Any]) -> str | None:
    """The adapter that recorded *manifest* from a deployed-agent call, or ``None``."""
    metadata = manifest.get("metadata")
    named = metadata.get("framework") if isinstance(metadata, dict) else None
    command = manifest.get("command")
    label = command[0] if isinstance(command, list) and command else command
    for name in _DEPLOYED_AGENT_ADAPTERS:
        if named == name or (isinstance(label, str) and label.startswith(f"@{name}:")):
            return name
    return None


def refuse_deployed_agent_call(
    operation: str,
    *,
    provider: str = "aws.bedrock",
    because: str = "calls a deployed agent, which mocked replay cannot serve",
) -> ReplayUnsupportedSurfaceError:
    """Report *operation* as refused to the replay and return the error to raise.

    Refused under every divergence policy, ``--permissive`` included: there is no
    recorded answer to serve, and a live call would reach the agent again.
    """
    from novafabric.replay._contract import ReplayEventLog

    error = ReplayUnsupportedSurfaceError(
        f"{operation} {because}; refused",
        provider=provider,
        surface=operation,
    )
    events = ReplayEventLog(os.environ.get("NOVAFABRIC_REPLAY_EVENTS_PATH") or None)
    events.emit("divergence", policy="fail", **error.as_dict())
    return error


def block_remote_agent_clients() -> None:
    """In this process, refuse what the A2A SDK and ``RemoteGraph`` send to an agent.

    For a process a replay re-ran. Neither SDK is imported here: each client is
    patched once the workload has imported it.
    """
    from novafabric.capture.hooks._deferred import register_post_import_hook

    register_post_import_hook("a2a.client.base_client", _block_a2a_client)
    register_post_import_hook("langgraph.pregel.remote", _block_remote_graph)


def _block_a2a_client(module: Any) -> None:
    # Every ``BaseClient`` operation passes here before its transport, whatever
    # the address, the reads too: none has a recorded answer.
    async def refused(client: Any, args: Any) -> None:
        raise refuse_deployed_agent_call(f"A2A {args.method}", provider="a2a")

    # An a2a-sdk before 1.0 has no such place, so its client cannot be made at all.
    def refused_client(client: Any, *args: Any, **kwargs: Any) -> None:
        raise refuse_deployed_agent_call("A2A BaseClient", provider="a2a")

    if hasattr(module.BaseClient, "_intercept_before"):
        module.BaseClient._intercept_before = refused
    else:
        module.BaseClient.__init__ = refused_client


def _block_remote_graph(module: Any) -> None:
    # Every ``RemoteGraph`` request takes its SDK client from one of these two.
    def refused(graph: Any) -> None:
        raise refuse_deployed_agent_call("RemoteGraph", provider="langgraph")

    module.RemoteGraph._validate_client = refused
    module.RemoteGraph._validate_sync_client = refused
