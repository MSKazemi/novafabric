"""Serves Pydantic AI tool calls in a mocked replay (ADR-0306 slice 3, experimental).

The same server as the Google ADK one (``_adk_tool_server``): one-to-one matching by the
model's tool call id when it recurs with the same name and arguments, else by name +
after-redaction argument digest; an unmatched or unservable call is refused *before the
tool body runs*; ``--permissive`` and ``replay.yaml`` ``tool_overrides`` go through
``_policy.decide_intercepted``.

A refusal is an exception raised from the toolset. An ``on_tool_execute_error`` hook of
the workload can swallow it, so the divergence is in the event log first and the replay
still fails.
"""

from __future__ import annotations

from typing import Any

from novafabric.adapters._oai_tool_seam import Served
from novafabric.adapters._pydantic_ai_tool_seam import CALL_ID_EXT
from novafabric.replay._adk_tool_server import AdkToolServer
from novafabric.replay._contract import TOOL_SURFACE_PYDANTIC_AI


class PydanticAiToolServer(AdkToolServer):
    """The Pydantic AI replay server: one matcher, Pydantic AI records only."""

    SURFACE = TOOL_SURFACE_PYDANTIC_AI
    CALL_ID_EXT = CALL_ID_EXT
    SUBJECT = "the Pydantic AI tool"
    FAILURE_SERVED_REASON = (
        "the record is a failure, and Pydantic AI tool failures are not served"
    )

    def _answer(self, value: Any) -> Any:
        return Served(value)
