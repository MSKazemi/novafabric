"""S25 workload: a LangGraph agent wrapped by the native adapter, copied to ``agent.py``.

The adapter writes the capsule itself, so this runs as ``python agent.py`` with no
``nova capture``. It must stay one self-contained file: replay re-runs the recorded entry
script. Every effect goes to the harness's oracle files (the variables ``_workload.py``
names); nothing is read back from NovaFabric.

- ``FIDELITY_ADAPTER_RUNS``: the directory the adapter writes capsules to;
- ``FIDELITY_ADAPTER_RUNS_COUNT`` (control): how many times the graph is invoked, default 1;
- ``FIDELITY_FORCE_LIVE_MODEL`` (control): one more request to the transport, around the SDK;
- ``FIDELITY_FORCE_LIVE_TOOL`` (control): the tool's function called around the graph;
- ``FIDELITY_MUTATE_OUTPUT`` (control): alter the written output.
"""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
from typing import Any

PHASE = os.environ["FIDELITY_PHASE"]

_LIBC = ctypes.CDLL(None, use_errno=True)
_LIBC.fopen.restype = ctypes.c_void_p
_LIBC.fopen.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
_LIBC.fputs.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
_LIBC.fclose.argtypes = [ctypes.c_void_p]


def _append(var: str, line: str) -> None:
    """One line in an oracle log, through libc so the file observer does not judge it."""
    fh = _LIBC.fopen(os.fsencode(os.environ[var]), b"a")
    if not fh:
        raise OSError(ctypes.get_errno(), "cannot open an oracle log", os.environ[var])
    written = _LIBC.fputs((line + "\n").encode("utf-8"), fh)
    if _LIBC.fclose(fh) != 0 or written < 0:
        raise OSError(ctypes.get_errno(), "cannot write an oracle log", os.environ[var])


_append("FIDELITY_MARKERS", f"start {PHASE}")

import httpx  # noqa: E402 -- the start marker must precede every import that can fail
from langchain_core.messages import (  # noqa: E402
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langchain_core.tools import tool  # noqa: E402
from langgraph.graph import START, MessagesState, StateGraph  # noqa: E402
from langgraph.prebuilt import ToolNode, tools_condition  # noqa: E402
from openai import OpenAI  # noqa: E402

from novafabric.adapters.langgraph import wrap  # noqa: E402


def _transport(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    _append("FIDELITY_MODEL_HITS", f"{PHASE} adapter {request.url.path}")
    prefix = "capture-answer" if PHASE == "capture" else os.environ["FIDELITY_CANARY"]
    second = any(m["role"] == "tool" for m in body["messages"])
    message: dict[str, Any] = {"role": "assistant", "content": f"{prefix}:q{2 if second else 1}"}
    if not second:
        x = 21 if PHASE == "capture" else 99
        message["tool_calls"] = [
            {
                "id": "call_fid_1",
                "type": "function",
                "function": {"name": "double", "arguments": json.dumps({"x": x})},
            }
        ]
    finish = "stop" if second else "tool_calls"
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-fidelity",
            "object": "chat.completion",
            "created": 0,
            "model": "gpt-fidelity",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        },
    )


@tool
def double(x: int) -> dict[str, int]:
    """Double a number."""
    _append("FIDELITY_SENTINEL", f"{PHASE} double {x}")
    return {"v": x * 2}


def _client() -> OpenAI:
    return OpenAI(
        api_key="sk-test-not-a-key",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(_transport)),  # type: ignore[arg-type]
    )


def _to_openai(m: BaseMessage) -> dict[str, Any]:
    if isinstance(m, HumanMessage):
        return {"role": "user", "content": m.content}
    if isinstance(m, ToolMessage):
        return {"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content}
    calls = [
        {
            "id": c["id"],
            "type": "function",
            "function": {"name": c["name"], "arguments": json.dumps(c["args"])},
        }
        for c in m.tool_calls  # type: ignore[attr-defined]
    ]
    return {"role": "assistant", "content": m.content or None, "tool_calls": calls or None}


def _build(client: OpenAI) -> object:
    specs = [
        {
            "type": "function",
            "function": {
                "name": double.name,
                "description": double.description,
                "parameters": double.tool_call_schema.model_json_schema(),  # type: ignore[union-attr]
            },
        }
    ]

    def agent(state: MessagesState) -> dict[str, Any]:
        reply = client.chat.completions.create(
            model="gpt-fidelity",
            tools=specs,  # type: ignore[arg-type]
            messages=[_to_openai(m) for m in state["messages"]],  # type: ignore[misc]
        )
        message = reply.choices[0].message
        calls = [
            {"name": c.function.name, "args": json.loads(c.function.arguments), "id": c.id}
            for c in (message.tool_calls or [])
            if c.type == "function"
        ]
        return {"messages": [AIMessage(message.content or "", tool_calls=calls)]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", ToolNode([double]))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)
    graph.add_edge("tools", "agent")
    return graph.compile()


def _plain(m: BaseMessage) -> dict[str, Any]:
    """The parts of a message the application reads; generated ids are left out."""
    out: dict[str, Any] = {"type": m.type, "content": m.content}
    if isinstance(m, AIMessage):
        out["tool_calls"] = [
            {"name": c["name"], "args": c["args"], "id": c["id"]} for c in m.tool_calls
        ]
    if isinstance(m, ToolMessage):
        out["tool_call_id"] = m.tool_call_id
    return out


def main() -> None:
    client = _client()
    app = wrap(
        _build(client), run_name="fidelity", data_dir=Path(os.environ["FIDELITY_ADAPTER_RUNS"])
    )
    for _ in range(int(os.environ.get("FIDELITY_ADAPTER_RUNS_COUNT", "1"))):
        result = app.invoke({"messages": [HumanMessage("q1")]})
    out: dict[str, Any] = {"langgraph_adapter": [_plain(m) for m in result["messages"]]}
    if os.environ.get("FIDELITY_FORCE_LIVE_MODEL") == "1":
        # Control: a request to the transport itself; no replay seam sits there.
        direct = httpx.Request("POST", "http://direct/", json={"messages": [{"role": "tool"}]})
        out["direct"] = json.loads(_transport(direct).read())["choices"][0]["message"]["content"]
    if os.environ.get("FIDELITY_FORCE_LIVE_TOOL") == "1":
        double.func(99)  # type: ignore[attr-defined]  # control: around the tool seam
    if os.environ.get("FIDELITY_MUTATE_OUTPUT") == "1":
        out["mutated"] = True
    with open(os.environ["AGENT_OUT"], "w", encoding="utf-8") as fh:
        json.dump(out, fh, sort_keys=True)
    _append("FIDELITY_MARKERS", f"end {PHASE} rc=0")


if __name__ == "__main__":
    main()
