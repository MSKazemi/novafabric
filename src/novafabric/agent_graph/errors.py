"""Named exception classes for the agent execution-graph projection (ADR-0124)."""

from __future__ import annotations


class AgentGraphError(Exception):
    """Base class for agent execution-graph errors."""


class CapsuleNotFoundError(AgentGraphError):
    """The given path is not a readable Run Capsule directory."""


class GraphSourceUnreadableError(AgentGraphError):
    """A graph source file is present but cannot be used.

    ``model-calls.jsonl``, ``tool-calls.jsonl`` or ``trace.jsonl`` is a
    symbolic link, FIFO, device or directory, or the process may not read it.
    Reading it as empty would yield a graph, and a ``graph_digest``, silently
    missing every record of that file.
    """
