"""Which tool calls a served model reply asked for ran live, by name.

Replay serves a tool call only when the capsule holds a record of that tool. When a served
model reply asks for another one -- a plain function, a framework's own tool, a provider's
client-side tool such as ``bash`` -- the workload runs it itself, live. Replay cannot see a
function body run, but it sees what the workload does next, and that tells the cases apart:

* :data:`RAN_LIVE` -- a later model request sends back a result for that call, and replay
  served none. The workload produced it (by running the tool, or by answering for it);
* :data:`NOT_KNOWN` -- the tool may have run: no result was sent back, or another recorded
  tool was served before it was, and may be the same function under its own name;
* :data:`OUTPUT_ONLY` -- no result was sent back, at capture neither, and the request allowed
  only that one tool. This is how structured output is asked for, and then there is no
  function to run. A forced function that answers nobody looks the same;
* :data:`HANDOFF` -- an OpenAI Agents SDK hand-off: the request offered the tool, and the
  SDK answers it by naming the next agent, and runs no tool.

A call answered by an MCP tool under a prefixed name (``server__tool`` for ``tool``) was
served or counted on the MCP surface and is not listed. ``delete_user`` is a name of its own
as well as "``user`` of the server ``delete``", so a single ``_`` or ``-`` does not show that
the call was served: it stays :data:`NOT_KNOWN`. Pure functions; no import-time IO.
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

#: A run of separators, or one other character.
_PIECES = re.compile(r"[-./:]+|[^-./:]")
_AGENT_NAME_CHAR = re.compile(r"[^a-zA-Z0-9_]")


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


def tools_offered(request: Any) -> frozenset[str]:
    """The names of the tools *request* declares, in the shapes of :func:`only_tool_allowed`."""
    request = _dict(request)
    tools = request.get("tools", _dict(request.get("toolConfig")).get("tools"))
    names: set[str | None] = set()
    for tool in tools if isinstance(tools, (list, tuple)) else ():
        functions = _dict(tool).get("functionDeclarations")
        names.update(map(_tool_name, _list(functions) or [tool]))
    return frozenset(name for name in names if name is not None)


def is_handoff_answer(name: str, value: Any) -> bool:
    """Is *value* what the OpenAI Agents SDK answers a hand-off with? It is exactly
    ``{"assistant": "<agent name>"}``, and the tool is named ``transfer_to_`` and that
    agent's name, as the SDK writes it."""
    if not name.startswith("transfer_to_") or not isinstance(value, str):
        return False
    try:
        answer = json.loads(value)
    except ValueError:
        return False
    return (
        isinstance(answer, dict) and list(answer) == ["assistant"]
        and isinstance(answer["assistant"], str)
        and name == "transfer_to_" + _AGENT_NAME_CHAR.sub("_", answer["assistant"]).lower()
    )


def prefix_separator(name: str, tool: str) -> str | None:
    """What stands between a prefix and *tool* in *name*; ``None`` when *name* is not *tool*
    with a prefix. Clients put the server's name there to make tool names unique."""
    pieces, wanted = _PIECES.findall(name), _PIECES.findall(tool)
    before = len(pieces) - len(wanted)
    if not wanted or before < 1:
        return None
    if [_plain(p) for p in pieces[before:]] != [_plain(p) for p in wanted]:
        return None
    start = before
    while start and _plain(pieces[start - 1]) == "_":
        start -= 1
    return "".join(pieces[start:before]) or None


def _plain(piece: str) -> str:
    return "_" if piece[0] in "-./:" else piece


def is_prefixed(name: str, tool: str) -> bool:
    """Is *name* certainly an MCP tool's name with a server prefix? One ``_`` or ``-`` is not
    enough: it is also what joins the words of a name."""
    return prefix_separator(name, tool) not in (None, "_", "-")


@dataclass
class _Asked:
    name: str
    call_id: str | None
    model_call_id: Any
    outcome: str
    #: A recorded tool was served after the reply asked for this one.
    served_since: bool = False
    #: The workload sent its result back.
    answered: bool = False


@dataclass
class UndeclaredTools:
    """The calls asked for in one replay, folded from its event log in order."""

    _calls: list[_Asked] = field(default_factory=list)
    #: Tool name -> the served MCP tool it may be, by a single separator only.
    _similar: dict[str, str] = field(default_factory=dict)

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
                call.answered = True

    def intercepted(self, tool_name: Any, *, mcp: bool) -> None:
        """A recorded tool was called, and is counted on its own surface."""
        name = str(tool_name)
        # What the workload answered before this call was not answered by it.
        waiting = [c for c in self._calls if mcp and not c.answered]
        for call in waiting:
            if is_prefixed(call.name, name):
                self._calls = [c for c in self._calls if c is not call]
                return
        for call in waiting:
            if prefix_separator(call.name, name) is not None:
                call.outcome = NOT_KNOWN
                self._similar.setdefault(call.name, name)
                break
        for call in self._calls:
            call.served_since = True

    def refused(self, model_call_id: Any) -> None:
        """``--refuse-undeclared`` kept this reply from the workload."""
        self._calls = [c for c in self._calls if c.model_call_id != model_call_id]

    def counts(self) -> dict[tuple[str, str], int]:
        """``(tool name, outcome)`` -> how many calls, in the order first asked."""
        return dict(Counter((c.name, c.outcome) for c in self._calls))

    def similar(self) -> dict[str, str]:
        """Tool name -> the served MCP tool it may be, for the calls that are not known."""
        unknown = {c.name for c in self._calls if c.outcome == NOT_KNOWN}
        return {name: tool for name, tool in self._similar.items() if name in unknown}


def _names(names: list[str]) -> str:
    return _listed([repr(n) for n in names])


def _listed(names: list[str]) -> str:
    shown = ", ".join(names[:MAX_LISTED_UNDECLARED])
    more = len(names) - MAX_LISTED_UNDECLARED
    return shown + (f" and {more} more" if more > 0 else "")


def note_for(
    counts: dict[tuple[str, str], int], similar: dict[str, str] | None = None
) -> str:
    """What happened, by tool name, and what to do about it. *similar*: see
    :meth:`UndeclaredTools.similar`."""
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
    if similar:
        pairs = [f"{name!r} ({tool!r} was served)" for name, tool in similar.items()]
        said.append(
            f"{_listed(pairs)} may be a served MCP tool with a server name before it, or another "
            "tool: a single '_' or '-' between the two does not tell which"
        )
    if OUTPUT_ONLY in by:
        said.append(
            f"{_names(by[OUTPUT_ONLY])} was asked for as structured output (the only tool the "
            "request allowed, and no result sent back, as at capture); if it names a function, "
            "that ran live"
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
