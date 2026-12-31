"""A tool that ran live during a mocked replay is named, and the run is never ``faithful``.

Replay serves only the tools the capsule holds a record of. When a served model reply asks for
another one, the workload runs it itself. A real agent runs under ``nova capture`` and is re-run
by ``nova replay``, on more than one SDK path, because each sends a tool's result back in its
own shape. ``AGENT_SIDE`` logs what ran, so "it ran live" is observed here, not inferred.

The other half matters as much: structured output, an agent hand-off and an MCP tool under a
prefixed name also read as "the model asked for an unknown tool", and run nothing live. They
keep ``faithful``; a verdict that is never ``faithful`` would say nothing.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from _mocked_replay_agent import openai_body, responses_body, write_fake_anthropic
from _wire_agent import write_registry
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay._contract import summarize
from novafabric.replay._undeclared_tools import (
    HANDOFF,
    NOT_KNOWN,
    OUTPUT_ONLY,
    RAN_LIVE,
    is_handoff_answer,
    is_prefixed,
    note_for,
    only_tool_allowed,
    prefix_separator,
    tools_offered,
)
from novafabric.replay._wire_tool_calls import gemini_results, wire_tool_calls

runner = CliRunner()

AGENT = r'''
import asyncio, json, os, sys

CANNED = json.loads(os.environ.get("AGENT_CANNED") or "null")  # unset during replay
served = [0]


def side(text):
    with open(os.environ["AGENT_SIDE"], "a") as fh:
        fh.write(text + "\n")


def handler(request):
    import httpx
    if CANNED is None:
        raise RuntimeError("network reached during replay")
    served[0] += 1
    return httpx.Response(200, json=CANNED[served[0] - 1])


def openai_client(asynchronous=False):
    import httpx, openai
    cls, http = ((openai.AsyncOpenAI, httpx.AsyncClient) if asynchronous
                 else (openai.OpenAI, httpx.Client))
    return cls(api_key="sk-test", max_retries=0, base_url="http://model.invalid/v1",
               http_client=http(transport=httpx.MockTransport(handler)))


def get_weather(city):
    side("get_weather")
    return "sunny"


def chat(run, tools=None, **request):
    create = openai_client().chat.completions.create
    messages = [{"role": "user", "content": "q"}]
    call = create(model="m", messages=messages, **request).choices[0].message.tool_calls[0]
    function = {"name": call.function.name, "arguments": call.function.arguments}
    result = run(call.function.name, json.loads(call.function.arguments))
    if result is None:
        return "stopped"
    messages += [
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": call.id, "type": "function", "function": function}]},
        {"role": "tool", "tool_call_id": call.id, "content": result},
    ]
    return create(model="m", messages=messages).choices[0].message.content


def chat_loop():
    return chat(lambda name, args: get_weather(**args))


def chat_no_result():
    return chat(lambda name, args: get_weather(**args) and None)


def structured_output():
    tool = {"type": "function", "function": {"name": "City", "parameters": {"type": "object"}}}
    return chat(lambda name, args: print(args["city"]), tools=[tool],
                tool_choice={"type": "function", "function": {"name": "City"}})


def responses_loop():
    create = openai_client().responses.create
    first = create(model="m", input="q")
    (call,) = [item for item in first.output if item.type == "function_call"]
    output = get_weather(**json.loads(call.arguments))
    return create(model="m", previous_response_id=first.id, input=[
        {"type": "function_call_output", "call_id": call.call_id, "output": output}
    ]).output_text


def anthropic_bash():
    """Anthropic's own client-side tool: the model asks, the workload runs the command."""
    import anthropic
    create = anthropic.Anthropic().messages.create
    messages = [{"role": "user", "content": "q"}]
    first = create(model="claude-x", max_tokens=9, messages=messages,
                   tools=[{"type": "bash_20250124", "name": "bash"}])
    (use,) = [b for b in first.content if b.type == "tool_use"]
    side(use.name)
    messages += [
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": use.id, "name": use.name, "input": use.input}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": use.id, "content": "out"}]},
    ]
    return create(model="claude-x", max_tokens=9, messages=messages).content[0].text


def mcp_prefixed():
    from mcp.server.fastmcp import FastMCP
    from mcp.shared.memory import create_connected_server_and_client_session
    server = FastMCP("wx")

    @server.tool()
    def forecast(city: str) -> str:
        return "sunny"

    async def call(name, args):
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            result = await session.call_tool(name.removeprefix("wx__"), args)
            return result.content[0].text

    return chat(lambda name, args: asyncio.run(call(name, args)))


def agents_handoff():
    from agents import Agent, OpenAIResponsesModel, Runner, set_tracing_disabled
    set_tracing_disabled(True)
    model = OpenAIResponsesModel("m", openai_client(asynchronous=True))
    billing = Agent(name="Billing", model=model)
    front = Agent(name="Front", model=model, handoffs=[billing])
    return asyncio.run(Runner.run(front, "q")).final_output


def wire(path):
    """A provider reached over raw HTTP on loopback: replay serves the recorded body."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import httpx

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            if CANNED is None:
                return self.send_error(500, "network reached during replay")
            served[0] += 1
            body = json.dumps(CANNED[served[0] - 1]).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}{path}"

    def post(body):
        reply = httpx.post(url, json=body)
        reply.raise_for_status()
        return reply.json()

    return post


def mistral_rest():
    post = wire("/mistral/v1/chat/completions")
    messages = [{"role": "user", "content": "q"}]
    message = post({"model": "m", "messages": messages})["choices"][0]["message"]
    (call,) = message["tool_calls"]
    result = get_weather(**json.loads(call["function"]["arguments"]))
    messages += [message, {"role": "tool", "tool_call_id": call["id"], "content": result}]
    return post({"model": "m", "messages": messages})["choices"][0]["message"]["content"]


def gemini_rest():
    post = wire("/gemini/v1beta/models/m:generateContent")
    contents = [{"role": "user", "parts": [{"text": "q"}]}]
    content = post({"contents": contents})["candidates"][0]["content"]
    call = content["parts"][0]["functionCall"]
    result = {"name": call["name"], "response": {"result": get_weather(**call["args"])}}
    contents += [content, {"role": "user", "parts": [{"functionResponse": result}]}]
    return post({"contents": contents})["candidates"][0]["content"]["parts"][0]["text"]


print(globals()[sys.argv[1]]())
'''


def _responses_text(text: str) -> dict[str, Any]:
    return responses_body(text=text, rid="resp_2")


def _anthropic(rid: str, stop: str, block: dict[str, Any]) -> dict[str, Any]:
    return {"id": rid, "model": "claude-x", "stop_reason": stop, "content": [block]}


def _gemini(part: dict[str, Any]) -> dict[str, Any]:
    return {"candidates": [{"content": {"role": "model", "parts": [part]}}]}


GEMINI_CALL = _gemini({"functionCall": {"name": "get_weather", "args": {"city": "Paris"}}})
WEATHER = ("call_1", "get_weather", {"city": "Paris"})
CANNED: dict[str, list[dict[str, Any]]] = {
    "chat_loop": [openai_body(tool_calls=[WEATHER], rid="r1"), openai_body(content="ok", rid="r2")],
    "chat_no_result": [openai_body(tool_calls=[WEATHER], rid="r1")],
    "structured_output": [openai_body(tool_calls=[("call_1", "City", {"city": "P"})], rid="r1")],
    "responses_loop": [responses_body(calls=[WEATHER], rid="resp_1"), _responses_text("ok")],
    "anthropic_bash": [
        _anthropic("m1", "tool_use", {
            "type": "tool_use", "id": "toolu_1", "name": "bash", "input": {"command": "ls"}}),
        _anthropic("m2", "end_turn", {"type": "text", "text": "ok"}),
    ],
    "mistral_rest": [
        openai_body(tool_calls=[WEATHER], rid="r1"), openai_body(content="ok", rid="r2")
    ],
    "gemini_rest": [GEMINI_CALL, _gemini({"text": "ok"})],
    "mcp_prefixed": [
        openai_body(tool_calls=[("call_1", "wx__forecast", {"city": "P"})], rid="r1"),
        openai_body(content="ok", rid="r2"),
    ],
    "agents_handoff": [
        responses_body(calls=[("call_1", "transfer_to_billing", {})], rid="resp_1"),
        _responses_text("ok"),
    ],
}


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, *flags: str
) -> tuple[Any, dict[str, Any], list[str]]:
    """Capture and replay one path: the CLI result, the replay result, what ran live."""
    agent, side = tmp_path / "agent.py", tmp_path / "side.log"
    agent.write_text(AGENT)
    if path == "anthropic_bash":
        sdk = write_fake_anthropic(tmp_path / "fake_sdk")
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join(
            filter(None, [str(sdk), os.environ.get("PYTHONPATH")])
        ))
        monkeypatch.setenv("FAKE_ANTHROPIC_CANNED", json.dumps(CANNED[path]))
    else:
        pytest.importorskip("openai")
    if path.endswith("_rest"):
        monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(write_registry(tmp_path)))
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("AGENT_SIDE", str(side))
    monkeypatch.setenv("AGENT_CANNED", json.dumps(CANNED[path]))
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    captured = runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent), path]
    )
    assert captured.exit_code == 0, captured.output
    for name in ("AGENT_CANNED", "FAKE_ANTHROPIC_CANNED", "NOVA_CAPTURE_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    side.unlink(missing_ok=True)
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    result = runner.invoke(app, ["replay", str(capsule), "-o", str(replays), *flags])
    (made,) = replays.iterdir()
    ran = side.read_text().splitlines() if side.exists() else []
    return result, yaml.safe_load((made / "replay_result.yaml").read_text()), ran


def _check(replay: dict[str, Any], name: str) -> dict[str, Any] | None:
    found = [c for c in replay["fidelity"]["checks"] if c["name"] == name]
    return found[0] if found else None


@pytest.mark.parametrize(
    ("path", "tool", "outcome"),
    [
        ("chat_loop", "get_weather", RAN_LIVE),
        ("responses_loop", "get_weather", RAN_LIVE),
        ("anthropic_bash", "bash", RAN_LIVE),
        ("mistral_rest", "get_weather", RAN_LIVE),
        ("gemini_rest", "get_weather", RAN_LIVE),
        ("chat_no_result", "get_weather", NOT_KNOWN),
    ],
)
def test_a_tool_that_ran_live_is_named_and_never_faithful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, tool: str, outcome: str
) -> None:
    result, replay, ran = _run(tmp_path, monkeypatch, path, "--require-faithful")
    assert ran == [tool]  # it did run live

    assert replay["status"] == "success", replay.get("divergence_reason")  # not refused
    assert replay["replay_contract"]["tool_calls_undeclared"] == [
        {"tool_name": tool, "outcome": outcome, "count": 1}
    ]
    fidelity = replay["fidelity"]
    assert fidelity["verdict"] == "not_compared", fidelity
    assert repr(tool) in fidelity["reason"]
    assert "record.tool" in fidelity["reason"] and "--refuse-undeclared" in fidelity["reason"]
    live = _check(replay, "live_calls")
    assert live is not None and live["equal"] is None  # never "no live calls"
    said = " ".join(result.output.split())
    mark = "[LIVE]" if outcome == RAN_LIVE else "[LIVE?]"
    assert f"{mark} tool call (undeclared: {tool})" in said
    assert result.exit_code == 4, result.output


@pytest.mark.parametrize(
    ("path", "module", "outcome"),
    [
        ("structured_output", "openai", OUTPUT_ONLY),
        ("agents_handoff", "agents", HANDOFF),
        ("mcp_prefixed", "mcp", None),
    ],
)
def test_an_unknown_name_that_ran_nothing_live_keeps_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, module: str, outcome: str | None
) -> None:
    pytest.importorskip(module)
    result, replay, _ = _run(tmp_path, monkeypatch, path, "--require-faithful")

    assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    assert result.exit_code == 0, result.output
    # No tool call ran live. (The MCP case also names its session set-up, which did.)
    assert "[LIVE] tool call" not in result.output and "[LIVE?]" not in result.output
    listed = replay["replay_contract"].get("tool_calls_undeclared", [])
    assert [entry["outcome"] for entry in listed] == ([outcome] if outcome else [])
    check = _check(replay, "undeclared_tool_calls")
    assert (check is None) if outcome is None else check["advisory"] is True


# ── the fold, one case at a time ─────────────────────────────────────────────


def _asked(name: str = "fetch", call_id: str | None = "c1", **over: Any) -> dict[str, Any]:
    return {"event": "undeclared_tool_asked", "model_call_id": "m1",
            "calls": [{"id": call_id, "name": name, "output_only": False, **over}]}


ANSWERED = {"event": "undeclared_tool_answered", "tool_call_id": "c1", "handoff": False}


def _served(name: str, surface: str) -> dict[str, Any]:
    return {"event": "tool_mocked", "tool_name": name, "surface": surface}


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ([_asked()], {("fetch", NOT_KNOWN): 1}),
        ([_asked(), ANSWERED], {("fetch", RAN_LIVE): 1}),
        ([_asked(), _asked(call_id="c2")], {("fetch", NOT_KNOWN): 2}),
        # An answer proves work was done, also for a tool that was forced.
        ([_asked(output_only=True)], {("fetch", OUTPUT_ONLY): 1}),
        ([_asked(output_only=True), ANSWERED], {("fetch", RAN_LIVE): 1}),
        # A recorded tool served meanwhile may be the same function: weaker, still said.
        ([_asked(), _served("impl", "record.tool"), ANSWERED], {("fetch", NOT_KNOWN): 1}),
        # An MCP tool under a prefixed name was served; an unrelated one was not it.
        ([_asked("srv__fetch"), _served("fetch", "mcp"), ANSWERED], {}),
        # With one `_` it may be another tool altogether, that ran live: never dropped.
        ([_asked("delete_user"), _served("user", "mcp"), ANSWERED],
         {("delete_user", NOT_KNOWN): 1}),
        ([_asked("delete_user", output_only=True), _served("user", "mcp")],
         {("delete_user", NOT_KNOWN): 1}),
        # A tool served after the workload answered the call did not answer it.
        ([_asked("srv__fetch"), ANSWERED, _served("fetch", "mcp")],
         {("srv__fetch", RAN_LIVE): 1}),
        ([_asked("fetch"), _served("other", "mcp"), ANSWERED], {("fetch", NOT_KNOWN): 1}),
        # The reply --refuse-undeclared stopped never reached the workload.
        ([_asked(), {"event": "divergence", "kind": "undeclared_tool_refused",
                     "message": "x", "model_call_id": "m1"}], {}),
    ],
)
def test_the_event_log_is_folded_by_name_and_outcome(
    events: list[dict[str, Any]], expected: dict[tuple[str, str], int]
) -> None:
    from novafabric.replay._contract import TOOL_SURFACE_MCP

    events = [
        {**e, "surface": TOOL_SURFACE_MCP} if e.get("surface") == "mcp" else e for e in events
    ]
    report = summarize([], [], events, divergence_policy="fail", substitute_tools=True)
    assert report.undeclared_tools == expected


def test_the_note_says_why_a_similar_name_is_not_known() -> None:
    from novafabric.replay._contract import TOOL_SURFACE_MCP

    def note(served: str) -> str:
        events = [_asked("delete_user"), _served(served, TOOL_SURFACE_MCP), ANSWERED]
        report = summarize([], [], events, divergence_policy="fail", substitute_tools=True)
        assert report.undeclared_deciding
        return note_for(report.undeclared_tools, report.undeclared_similar)

    assert "'delete_user' ('user' was served)" in note("user")
    assert "was served)" not in note("fetch")


def _dispatch(
    tmp_path: Path, answered_at_capture: bool, tool: str, answer: str | None,
    offered: tuple[str, ...], **request: Any,
) -> dict[tuple[str, str], int]:
    """Serve a reply that asks for *tool*, then one more call, which sends *answer* back."""
    from novafabric.replay._contract import ReplayEventLog, read_events
    from novafabric.replay._dispatcher import MockModelDispatcher

    question: list[dict[str, Any]] = [{"role": "user", "content": "q"}]

    def record(rid: str, messages: list[dict[str, Any]], message: dict[str, Any]) -> dict[str, Any]:
        return {"model_call_id": rid, "gen_ai.system": "openai", "gen_ai.request.model": "m",
                "gen_ai.request.messages": messages, "status": "success",
                "gen_ai.response.choices": [{"index": 0, "message": message}]}

    result = {"role": "tool", "tool_call_id": "c1", "content": "x"}
    records = [
        record("m1", question, {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "name": tool, "arguments": "{}"}]}),
        record("m2", [*question, result] if answered_at_capture else question,
               {"role": "assistant", "content": "ok"}),
    ]
    log = tmp_path / "events.jsonl"
    dispatcher = MockModelDispatcher(
        records, events=ReplayEventLog(log), divergence_policy="warn",
        recorded_tool_names=frozenset(),
    )
    tools = [{"type": "function", "function": {"name": name}} for name in offered]
    dispatcher._take("openai", stream=False, asynchronous=False,
                     request={"model": "m", "messages": question, "tools": tools, **request})
    sent = [] if answer is None else [{**result, "content": answer}]
    dispatcher._take("openai", stream=False, asynchronous=False,
                     request={"model": "m", "messages": [*question, *sent]})
    report = summarize(
        records, [], read_events(log), divergence_policy="warn", substitute_tools=True
    )
    return report.undeclared_tools


@pytest.mark.parametrize(
    ("answered_at_capture", "outcome"),
    [
        (False, OUTPUT_ONLY),  # ordinary structured output: nobody ever answers it
        (True, NOT_KNOWN),  # at capture it had a result, so it is a function
    ],
)
def test_a_forced_tool_the_recorded_run_answered_is_no_structured_output(
    tmp_path: Path, answered_at_capture: bool, outcome: str
) -> None:
    found = _dispatch(tmp_path, answered_at_capture, "City", None, ("City",),
                      tool_choice={"type": "function", "function": {"name": "City"}})
    assert found == {("City", outcome): 1}


@pytest.mark.parametrize(
    ("offered", "agent", "outcome"),
    [
        (("transfer_to_billing_eu",), "Billing EU", HANDOFF),
        (("other",), "Billing EU", RAN_LIVE),  # the request offered no such hand-off
        (("transfer_to_billing_eu",), "Refunds", RAN_LIVE),  # another agent than the name says
    ],
)
def test_a_hand_off_is_one_the_request_offered(
    tmp_path: Path, offered: tuple[str, ...], agent: str, outcome: str
) -> None:
    answer = json.dumps({"assistant": agent})
    found = _dispatch(tmp_path, True, "transfer_to_billing_eu", answer, offered)
    assert found == {("transfer_to_billing_eu", outcome): 1}


def test_a_recorded_tool_replay_does_not_intercept_is_named() -> None:
    record = {"tool_call_id": "t1", "tool_name": "python_interpreter", "transport": "python"}
    report = summarize([], [record], [], divergence_policy="fail", substitute_tools=True)
    contract = report.as_dict()
    assert contract["tool_calls_not_interceptable"] == 1
    assert contract["tool_calls_not_interceptable_tools"] == ["python_interpreter"]


@pytest.mark.parametrize(
    ("request_", "expected"),
    [
        ({"tool_choice": {"type": "function", "function": {"name": "A"}}}, "A"),
        ({"tool_choice": {"type": "function", "name": "A"}}, "A"),
        ({"tool_choice": {"type": "tool", "name": "A"}}, "A"),
        ({"toolConfig": {"toolChoice": {"tool": {"name": "A"}}}}, "A"),
        ({"tool_choice": "required", "tools": [{"name": "A"}]}, "A"),
        ({"tool_choice": {"type": "any"}, "tools": [{"name": "A"}]}, "A"),
        ({"toolConfig": {"toolChoice": {"any": {}}, "tools": [{"toolSpec": {"name": "A"}}]}}, "A"),
        ({"tool_choice": "required", "tools": [{"name": "A"}, {"name": "B"}]}, None),
        ({"tool_choice": "auto", "tools": [{"name": "A"}]}, None),
        ({"tools": [{"name": "A"}]}, None),
        (None, None),
    ],
)
def test_only_a_forced_tool_reads_as_structured_output(
    request_: Any, expected: str | None
) -> None:
    assert only_tool_allowed(request_) == expected


def test_a_name_or_an_answer_that_only_looks_alike_is_not_excused() -> None:
    assert is_prefixed("srv__get-weather", "get_weather")
    assert not is_prefixed("get_weather", "get_weather")  # that one is declared
    assert not is_prefixed("forget_weather", "get_weather")
    assert prefix_separator("forget_weather", "get_weather") is None
    assert not is_prefixed("delete_user", "user") and not is_prefixed("web-search", "search")
    assert is_prefixed("srv/search", "search") and is_prefixed("mcp__srv__a-b", "a_b")
    assert prefix_separator("delete_user", "user") == "_"
    assert is_handoff_answer("transfer_to_b", '{"assistant": "B"}')
    assert not is_handoff_answer("transfer_to_b", '{"assistant": "B", "paid": 1}')
    assert not is_handoff_answer("transfer_money", '{"assistant": "B"}')
    assert not is_handoff_answer("transfer_to_b", "sent")


@pytest.mark.parametrize(
    ("request_", "expected"),
    [
        ({"tools": [{"type": "function", "function": {"name": "A"}}, {"name": "B"}]}, {"A", "B"}),
        ({"toolConfig": {"tools": [{"toolSpec": {"name": "A"}}]}}, {"A"}),
        ({"tools": [{"functionDeclarations": [{"name": "A"}, {"name": "B"}]}]}, {"A", "B"}),
        ({"tools": 3}, set()), ({"tools": [None, 3]}, set()), (None, set()),
    ],
)
def test_the_tools_a_request_offers_are_read(request_: Any, expected: set[str]) -> None:
    assert tools_offered(request_) == expected


def test_the_note_only_advises_when_something_may_have_run() -> None:
    assert "record.tool" in note_for({("f", RAN_LIVE): 1})
    assert "record.tool" not in note_for({("f", OUTPUT_ONLY): 1, ("g", HANDOFF): 1})


# ── replies served as the provider's own bytes (generic wire) ────────────────


def _sse(*events: dict[str, Any]) -> list[str]:
    return [*(f"data: {json.dumps(e)}\n\n" for e in events), "data: [DONE]\n\n"]


FETCH = {"type": "function_call", "id": "fc_1", "call_id": "c1", "name": "fetch"}


@pytest.mark.parametrize(
    ("chunks", "expected"),
    [
        ([json.dumps(openai_body(tool_calls=[("c1", "fetch", {})]))], [("c1", "fetch")]),
        # A streamed call: the name comes once, its arguments in later events.
        (_sse(
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "c1", "function": {"name": "fetch", "arguments": ""}}]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": "{}"}}]}}]},
        ), [("c1", "fetch")]),
        ([json.dumps({"output": [FETCH]})], [("c1", "fetch")]),
        # The item and the completed reply both carry the call: it is one call.
        (_sse({"item": FETCH}, {"response": {"output": [FETCH]}}), [("c1", "fetch")]),
        (_sse({"content_block": {"type": "tool_use", "id": "t1", "name": "bash"}}),
         [("t1", "bash")]),
        ([json.dumps(GEMINI_CALL)], [("function:get_weather", "get_weather")]),
        (_sse(GEMINI_CALL), [("function:get_weather", "get_weather")]),
        ([json.dumps([GEMINI_CALL])[:20], json.dumps([GEMINI_CALL])[20:]],
         [("function:get_weather", "get_weather")]),
        # A call named inside text or arguments is not a call.
        ([json.dumps(openai_body(content=json.dumps(GEMINI_CALL)))], []),
        ([json.dumps(_gemini({"text": "hello"}))], []),
        # Not a reply of a known shape: nothing named, nothing raised.
        (["not json"], []), ([], []), (["[1, null]"], []),
        ([json.dumps({"choices": 3, "output": "x", "content": {}, "candidates": [7]})], []),
    ],
)
def test_the_calls_in_a_recorded_body_are_read(
    chunks: list[str], expected: list[tuple[str, str]]
) -> None:
    assert [(c["id"], c["name"]) for c in wire_tool_calls(chunks)] == expected


def test_a_gemini_result_is_matched_by_function_name() -> None:
    part = {"functionResponse": {"name": "fetch", "response": {"result": 1}}}
    assert gemini_results({"contents": [{"role": "user", "parts": [part, {"text": "x"}]}]}) == {
        "function:fetch": {"result": 1}
    }
    assert gemini_results({"contents": "x"}) == gemini_results(None) == {}


@pytest.mark.parametrize(
    ("config", "forced"),
    [
        ({"mode": "ANY", "allowedFunctionNames": ["City"]}, "City"),
        ({"mode": "ANY"}, None),  # two are offered
        ({"mode": "AUTO"}, None),
        ({"mode": "ANY", "allowedFunctionNames": 5}, None),
    ],
)
def test_a_function_gemini_is_forced_to_call(config: dict[str, Any], forced: str | None) -> None:
    tools = [{"functionDeclarations": [{"name": "City"}, {"name": "fetch"}]}]
    request = {"tools": tools, "toolConfig": {"functionCallingConfig": config}}
    assert only_tool_allowed(request) == forced
    assert only_tool_allowed({"tools": 3, "toolConfig": {"functionCallingConfig": config}}) == (
        forced
    )
