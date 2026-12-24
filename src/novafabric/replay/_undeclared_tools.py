"""Which tool calls a served model reply asked for ran live, by name.

Replay serves a tool call only when the capsule holds a record of that tool. When a served
model reply asks for another one -- a plain function, a framework's own tool, a provider's
client-side tool such as ``bash`` -- the workload runs it itself, live. Replay cannot see a
function body run, but it sees what the workload does next, and that tells the cases apart:

* :data:`RAN_LIVE` -- a later model request sends back a result for that call, and replay
  served none. The workload produced it (by running the tool, or by answering for it);
* :data:`NOT_KNOWN` -- the tool may have run: no result was sent back, or another recorded
  tool was served before it was, and may be the same function under its own name;
* :data:`OUTPUT_ONLY` -- no result was sent back and the request allowed only that one tool.
  This is how structured output is asked for, and then there is no function to run;
* :data:`HANDOFF` -- an OpenAI Agents SDK hand-off: the SDK answers it by naming the next
  agent, and runs no tool.

A call answered by an MCP tool under a prefixed name (``server__tool`` for ``tool``) was
served or counted on the MCP surface and is not listed. Pure functions; no import-time IO.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

RAN_LIVE = "ran_live"
NOT_KNOWN = "not_known"
OUTPUT_ONLY = "output_only"
HANDOFF = "handoff"

#: Outcomes that keep a replay from being ``faithful``.
DECIDING_OUTCOMES: tuple[str, ...] = (RAN_LIVE, NOT_KNOWN)

#: The events written in the replayed process.
ASKED_EVENT = "undeclared_tool_asked"
ANSWERED_EVENT = "undeclared_tool_answered"

#: Most (tool name, outcome) pairs listed in ``tool_calls_undeclared``.
MAX_LISTED_UNDECLARED = 50

_SEPARATORS = re.compile(r"[-./:]+")


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _tool_name(tool: Any) -> str | None:
    tool = _dict(tool)
    for holder in (tool, _dict(tool.get("function")), _dict(tool.get("toolSpec"))):
        if isinstance(holder.get("name"), str):
            return str(holder["name"])
    return None


def only_tool_allowed(request: Any) -> str | None:
    """The one tool *request* forces the model to call, or ``None``.

    Reads ``tool_choice`` of Chat Completions, Responses and Anthropic Messages, and
    ``toolConfig`` of Bedrock Converse and of Gemini. "Any tool" forces one only when one
    is offered.
    """
    request = _dict(request)
    config = _dict(request.get("toolConfig"))
    gemini = _dict(config.get("functionCallingConfig"))
    if gemini:
        if str(gemini.get("mode")).upper() != "ANY":
            return None
        allowed = _list(gemini.get("allowedFunctionNames")) or [
            _tool_name(f) for tool in _list(request.get("tools"))
            for f in _list(_dict(tool).get("functionDeclarations"))
        ]
        return allowed[0] if len(allowed) == 1 and isinstance(allowed[0], str) else None
    choice = request.get("tool_choice", config.get("toolChoice"))
    tools = request.get("tools", config.get("tools"))
    if isinstance(choice, dict):
        named = _tool_name(choice) or _tool_name(choice.get("tool"))
        if named is not None:
            return named
        choice = "any" if "any" in choice else choice.get("type")
    if choice in ("required", "any") and isinstance(tools, (list, tuple)) and len(tools) == 1:
        return _tool_name(tools[0])
    return None


def is_handoff_answer(name: str, value: Any) -> bool:
    """Is *value* what the OpenAI Agents SDK answers a hand-off with? It is exactly
    ``{"assistant": "<agent name>"}``, for a tool named ``transfer_to_<agent>``."""
    if not name.startswith("transfer_to_") or not isinstance(value, str):
        return False
    try:
        answer = json.loads(value)
    except ValueError:
        return False
    return (
        isinstance(answer, dict) and list(answer) == ["assistant"]
        and isinstance(answer["assistant"], str)
    )


def is_prefixed(name: str, tool: str) -> bool:
    """Is *name* an MCP tool's name with a server prefix, as clients make them unique?"""
    name, tool = _SEPARATORS.sub("_", name), _SEPARATORS.sub("_", tool)
    return bool(tool) and name.endswith("_" + tool)


@dataclass
class _Asked:
    name: str
    call_id: str | None
    model_call_id: Any
    outcome: str
    #: A recorded tool was served after the reply asked for this one.
    served_since: bool = False


@dataclass
class UndeclaredTools:
    """The calls asked for in one replay, folded from its event log in order."""

    _calls: list[_Asked] = field(default_factory=list)

    def asked(self, event: dict[str, Any]) -> None:
        for call in event.get("calls") or []:
            call = _dict(call)
            if isinstance(call.get("name"), str):
                self._calls.append(_Asked(
                    call["name"], call.get("id"), event.get("model_call_id"),
                    OUTPUT_ONLY if call.get("output_only") else NOT_KNOWN,
                ))

    def answered(self, event: dict[str, Any]) -> None:
        for call in self._calls:
            if call.call_id is not None and call.call_id == event.get("tool_call_id"):
                if event.get("handoff"):
                    call.outcome = HANDOFF
                else:
                    call.outcome = NOT_KNOWN if call.served_since else RAN_LIVE

    def intercepted(self, tool_name: Any, *, mcp: bool) -> None:
        """A recorded tool was called, and is counted on its own surface."""
        for i, call in enumerate(self._calls):
            if mcp and is_prefixed(call.name, str(tool_name)):
                del self._calls[i]
                return
        for call in self._calls:
            call.served_since = True

    def refused(self, model_call_id: Any) -> None:
        """``--refuse-undeclared`` kept this reply from the workload."""
        self._calls = [c for c in self._calls if c.model_call_id != model_call_id]

    def counts(self) -> dict[tuple[str, str], int]:
        """``(tool name, outcome)`` -> how many calls, in the order first asked."""
        return dict(Counter((c.name, c.outcome) for c in self._calls))


def _names(names: list[str]) -> str:
    shown = ", ".join(repr(n) for n in names[:MAX_LISTED_UNDECLARED])
    more = len(names) - MAX_LISTED_UNDECLARED
    return shown + (f" and {more} more" if more > 0 else "")


def note_for(counts: dict[tuple[str, str], int]) -> str:
    """What happened, by tool name, and what to do about it."""
    by: dict[str, list[str]] = {}
    for name, outcome in counts:
        by.setdefault(outcome, []).append(name)
    said = []
    if RAN_LIVE in by:
        said.append(
            f"{_names(by[RAN_LIVE])} ran live: the workload sent a result back to the model "
            "that replay did not serve, so any side effect happened again"
        )
    if NOT_KNOWN in by:
        said.append(
            f"{_names(by[NOT_KNOWN])} may have run live: a served model reply asks for it, "
            "replay served no call of that name, and what the workload did is not known"
        )
    if OUTPUT_ONLY in by:
        said.append(
            f"{_names(by[OUTPUT_ONLY])} was asked for as structured output (the only tool the "
            "request allowed, and no result sent back); if it names a function, that ran live"
        )
    if HANDOFF in by:
        said.append(f"{_names(by[HANDOFF])} handed over to another agent")
    note = "; ".join(said)
    if RAN_LIVE in by or NOT_KNOWN in by:
        note += (
            ". The capsule holds no recorded result under that name. To have it served, "
            "record it with record.tool or the framework's wrap_tools, under the name the "
            "model uses, and capture again with NOVA_CAPTURE_LEVEL=forensic (a lower level keeps "
            "no tool result to serve); to stop before it runs, use --refuse-undeclared (calls "
            "through the OpenAI and Anthropic SDKs)"
        )
    return note
