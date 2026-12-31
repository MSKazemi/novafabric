"""A replay does not invoke a Bedrock agent through the Bedrock adapters.

A call to a deployed Amazon Bedrock agent runs the agent, with whatever its tools
change, and mocked replay holds no answer for it: the wire hooks serve model calls,
not the agent services. So a capsule recorded from such a call is not re-run
(:func:`deployed_agent_adapter`), and a wrapped client refuses the call in a process
that a replay did re-run (:func:`refuse_deployed_agent_call`), for example the script
of a ``nova capture`` capsule.
"""
from __future__ import annotations

import os
from typing import Any

from novafabric.replay._errors import ReplayUnsupportedSurfaceError

#: ``framework`` of the adapters whose one call invokes a deployed agent:
#: Bedrock Agents Classic and Bedrock AgentCore.
_DEPLOYED_AGENT_ADAPTERS: tuple[str, ...] = (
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


def refuse_deployed_agent_call(operation: str) -> ReplayUnsupportedSurfaceError:
    """Report *operation* as refused to the replay and return the error to raise.

    Refused under every divergence policy, ``--permissive`` included: there is no
    recorded answer to serve, and a live call would invoke the agent again.
    """
    from novafabric.replay._contract import ReplayEventLog

    error = ReplayUnsupportedSurfaceError(
        f"{operation} invokes a deployed agent, which mocked replay cannot serve; refused",
        provider="aws.bedrock",
        surface=operation,
    )
    events = ReplayEventLog(os.environ.get("NOVAFABRIC_REPLAY_EVENTS_PATH") or None)
    events.emit("divergence", policy="fail", **error.as_dict())
    return error
