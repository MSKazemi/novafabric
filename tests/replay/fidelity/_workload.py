"""Fidelity-corpus workload: run as a script under ``nova capture`` / ``nova replay``.

Every observable effect is written to a file or a socket the *harness* owns, never
read back from NovaFabric:

- ``FIDELITY_MARKERS``: ``start <phase>`` on entry, ``end <phase> rc=<n>`` just before exit;
- ``FIDELITY_MODEL_HITS``: one line per request that reached the in-process fake
  OpenAI transport (a served replay never reaches it);
- ``FIDELITY_SENTINEL``: one line per run of a ``record.tool`` body;
- ``FIDELITY_SINK_PORT``: a loopback TCP sink that counts accepted connections;
- ``FIDELITY_OUTSIDE``: a directory outside the work dir (file side effects);
- ``FIDELITY_MCP_MESSAGES``: the ``mcp_stdio`` server's log of the messages it received
  (its ``tools/call`` lines go to ``FIDELITY_SENTINEL``);
  ``FIDELITY_MCP_SHAPE=structured`` makes it return ``structuredContent`` too;
  ``FIDELITY_MCP_EXTRA_LIVE`` (control) sends one more ``tools/call`` past ``call_tool``
  after the recorded ones and discards its answer;
- ``FIDELITY_ANTHROPIC_LOG``: the ``anthropic`` step's witness that its stand-in SDK (``_anthropic_standin``)
  was loaded and armed in this phase; the stand-in's own transport log goes to ``FIDELITY_MODEL_HITS``;
- ``FIDELITY_STDLIB_DRAWS``: one clock / random / uuid4 reading of the standard library,
  logged beside the outcome, never in it;
- ``FIDELITY_EXIT_EARLY`` (control) makes a replay exit 0 right after its start marker;
- ``FIDELITY_CHANGED_SOURCES``: which application-scoped sources (``_app_sources.py``)
  see changed inputs; unset means none at capture and all of them otherwise;
- ``FIDELITY_FORCE_LIVE_MODEL`` / ``FIDELITY_EXTRA_LIVE_MODEL``: controls. The first makes
  the first model call bypass the SDK (a recorded call goes unconsumed); the second, in the
  ``model`` step only, adds one call after all recorded calls and discards its answer;
- ``FIDELITY_FORCE_LIVE_TOOL`` (control, ``google_adk`` step): build the ADK runner without
  the tool plugin, so ADK runs the tool body itself;
- ``AGENT_OUT``: the workload's final output (digested by the outcome oracle).

The fake transport answers ``capture-answer:<prompt>`` when ``FIDELITY_PHASE`` is
``capture`` and ``FIDELITY_CANARY:<prompt>`` otherwise, so a replay output carrying the
canary was answered live.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys

PHASE = os.environ["FIDELITY_PHASE"]
STEPS = [s for s in os.environ.get("FIDELITY_STEPS", "").split(",") if s]


_LIBC = ctypes.CDLL(None, use_errno=True)
_LIBC.fopen.restype = ctypes.c_void_p
_LIBC.fopen.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
_LIBC.fputs.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
_LIBC.fclose.argtypes = [ctypes.c_void_p]


def _append(var: str, line: str) -> None:
    """One line in an oracle log of the harness.

    A measuring instrument, not an effect of the workload under test: each replay
    writes its own set, which no comparison should judge. So it is written through
    libc, which the file observer does not see -- the documented limit of the
    observer, used here on purpose.
    """
    fh = _LIBC.fopen(os.fsencode(os.environ[var]), b"a")
    if not fh:
        raise OSError(ctypes.get_errno(), "cannot open an oracle log", os.environ[var])
    written = _LIBC.fputs((line + "\n").encode("utf-8"), fh)
    # A lost line would read as "nothing happened": an absence oracle must not fail silently.
    if _LIBC.fclose(fh) != 0 or written < 0:
        raise OSError(ctypes.get_errno(), "cannot write an oracle log", os.environ[var])


_append("FIDELITY_MARKERS", f"start {PHASE}")

import httpx  # noqa: E402 -- the start marker must precede every import that can fail

from novafabric.capture import record  # noqa: E402


def _answer(prompt: str) -> str:
    prefix = "capture-answer" if PHASE == "capture" else os.environ["FIDELITY_CANARY"]
    return f"{prefix}:{prompt}"


def _prompt(body: dict) -> str:
    """The prompt as each API shape carries it (chat ``messages`` or Responses ``input``)."""
    if "messages" in body:
        return body["messages"][-1].get("content", "")
    return body.get("input", "")


def _sse(events: list[dict]) -> httpx.Response:
    payload = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    return httpx.Response(
        200, content=payload.encode(), headers={"content-type": "text/event-stream"}
    )


def _handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content or b"{}")
    prompt = _prompt(body)
    _append("FIDELITY_MODEL_HITS", f"{PHASE} openai {request.url.path} {prompt}")
    text = _answer(prompt)
    if request.url.path.endswith("/responses"):
        return httpx.Response(
            200,
            json={
                "id": "resp-fidelity",
                "object": "response",
                "created_at": 0,
                "model": "gpt-fidelity",
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "id": "msg-fidelity",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": text, "annotations": []}],
                    }
                ],
                "parallel_tool_calls": True,
                "tool_choice": "auto",
                "tools": [],
                "error": None,
                "incomplete_details": None,
                "usage": {
                    "input_tokens": 1,
                    "output_tokens": 1,
                    "total_tokens": 2,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
            },
        )
    base = {
        "id": "chatcmpl-fidelity",
        "created": 0,
        "model": "gpt-fidelity",
    }
    if body.get("stream"):

        def chunk(delta: dict, finish: str | None = None) -> dict:
            choice = {"index": 0, "delta": delta, "finish_reason": finish}
            return {**base, "object": "chat.completion.chunk", "choices": [choice]}

        half = len(text) // 2
        return _sse(
            [
                chunk({"role": "assistant", "content": ""}),
                chunk({"content": text[:half]}),
                chunk({"content": text[half:]}),
                chunk({}, "stop"),
            ]
        )
    return httpx.Response(
        200,
        json={
            **base,
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": text},
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        },
    )


@record.tool(mutation_class="read-only")
def lookup(x: int) -> dict:
    _append("FIDELITY_SENTINEL", f"{PHASE} lookup {x}")
    return {"v": x * 2}


def _force_live(client_http: httpx.Client, prompt: str) -> str:
    """Control: bypass the SDK so no dispatcher can serve this call (answered by the canary)."""
    resp = client_http.post(
        "http://model.invalid/v1/chat/completions",
        json={"model": "gpt-fidelity", "messages": [{"role": "user", "content": prompt}]},
    )
    return resp.json()["choices"][0]["message"]["content"]


def _live_requested(i: int) -> bool:
    return i == 0 and os.environ.get("FIDELITY_FORCE_LIVE_MODEL") == "1"


def _model(out: dict) -> None:
    import openai

    http_client = httpx.Client(transport=httpx.MockTransport(_handler))
    client = openai.OpenAI(
        api_key="sk-test-not-a-key", base_url="http://model.invalid/v1", http_client=http_client
    )
    answers = []
    for i, prompt in enumerate(("q1", "q2")):
        if i == 0 and os.environ.get("FIDELITY_FORCE_LIVE_MODEL") == "1":
            # Control: bypass the SDK so no dispatcher can serve this call.
            resp = http_client.post(
                "http://model.invalid/v1/chat/completions",
                json={"model": "gpt-fidelity", "messages": [{"role": "user", "content": prompt}]},
            )
            answers.append(resp.json()["choices"][0]["message"]["content"])
            continue
        r = client.chat.completions.create(
            model="gpt-fidelity", messages=[{"role": "user", "content": prompt}]
        )
        answers.append(r.choices[0].message.content)
    if os.environ.get("FIDELITY_EXTRA_LIVE_MODEL") == "1":
        # Control: every recorded call above was made through the SDK; this one goes out as
        # well, and its answer is dropped, so the outcome is exactly the recorded one.
        _force_live(http_client, "extra")
    out["model"] = answers


def _anthropic_canned() -> list[dict]:
    """The stand-in SDK's replies: recorded answers at capture, the canary variant otherwise."""
    live = PHASE != "capture"
    prefix = os.environ["FIDELITY_CANARY"] if live else "capture-answer"
    return [
        {
            "id": "msg_fid_1",
            "model": "claude-fidelity",
            "stop_reason": "tool_use",
            "content": [
                {"type": "text", "text": f"{prefix}:q1"},
                {
                    "type": "tool_use",
                    "id": "toolu_canary" if live else "toolu_fid_1",
                    "name": "double",
                    "input": {"x": 99 if live else 21},
                },
            ],
        },
        {
            "id": "msg_fid_2",
            "model": "claude-fidelity",
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": f"{prefix}:q2"}],
        },
    ]


def _anthropic_observation(reply) -> dict:
    return {
        "stop_reason": reply.stop_reason,
        "blocks": [
            {
                "type": b.type,
                "text": getattr(b, "text", None),
                "id": getattr(b, "id", None),
                "name": getattr(b, "name", None),
                "input": getattr(b, "input", None),
            }
            for b in reply.content
        ],
    }


def _anthropic(out: dict) -> None:
    import anthropic
    from anthropic.resources import messages as standin

    canned = _anthropic_canned()
    os.environ["FAKE_ANTHROPIC_CANNED"] = json.dumps(canned)
    _append("FIDELITY_ANTHROPIC_LOG", f"{PHASE} armed canned={len(canned)}")
    client = anthropic.Anthropic()
    common = {"model": "claude-fidelity", "max_tokens": 16}
    first = {**common, "messages": [{"role": "user", "content": "q1"}]}
    if _live_requested(0):
        # Control: below the hook, so no dispatcher can serve it (the canary variant answers).
        reply1 = standin.reach_transport(**first)
    else:
        reply1 = client.messages.create(**first)
    tool_use = next(b for b in reply1.content if b.type == "tool_use")
    result = tool_use.input["x"] * 2  # the application's own tool, not a recorded one
    assistant = [
        {"type": "text", "text": b.text}
        if b.type == "text"
        else {"type": "tool_use", "id": b.id, "name": b.name, "input": b.input}
        for b in reply1.content
    ]
    reply2 = client.messages.create(
        **common,
        messages=[
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": assistant},
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": tool_use.id, "content": str(result)}
                ],
            },
        ],
    )
    if os.environ.get("FIDELITY_EXTRA_LIVE_MODEL") == "1":
        # Control: every recorded call above went through ``create``; this one reaches the stand-in
        # transport as well, and its answer is dropped, so the outcome is exactly the recorded one.
        standin.reach_transport(**common, messages=[{"role": "user", "content": "extra"}])
    out["anthropic"] = {
        "calls": [_anthropic_observation(reply1), _anthropic_observation(reply2)],
        "tool_result": result,
    }


def _openai_kwargs() -> dict:
    return {"api_key": "sk-test-not-a-key", "base_url": "http://model.invalid/v1"}


def _model_async(out: dict) -> None:
    import asyncio

    import openai

    async def run() -> list[str]:
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        client = openai.AsyncOpenAI(http_client=http_client, **_openai_kwargs())
        answers = []
        for i, prompt in enumerate(("q1", "q2")):
            if _live_requested(i):
                answers.append(
                    _force_live(httpx.Client(transport=httpx.MockTransport(_handler)), prompt)
                )
                continue
            r = await client.chat.completions.create(
                model="gpt-fidelity", messages=[{"role": "user", "content": prompt}]
            )
            answers.append(r.choices[0].message.content)
        return answers

    out["model_async"] = asyncio.run(run())


def _model_stream(out: dict) -> None:
    import openai

    http_client = httpx.Client(transport=httpx.MockTransport(_handler))
    client = openai.OpenAI(http_client=http_client, **_openai_kwargs())
    answers = []
    for i, prompt in enumerate(("q1", "q2")):
        if _live_requested(i):
            answers.append(_force_live(http_client, prompt))
            continue
        stream = client.chat.completions.create(
            model="gpt-fidelity",
            messages=[{"role": "user", "content": prompt}],
            stream=True,
        )
        answers.append("".join(c.choices[0].delta.content or "" for c in stream if c.choices))
    out["model_stream"] = answers


def _stream_helper(out: dict) -> None:
    """Two calls through ``chat.completions.stream()`` to the harness's loopback server.

    The output holds what a consumer folds each stream into. How the stream looked on the
    way (each content and argument delta string, each final argument string) goes to a
    side log, so that the outcome and the bytes are asserted separately.
    """
    import openai

    base_url = os.environ["FIDELITY_OPENAI_URL"]
    client = openai.OpenAI(api_key="sk-test-not-a-key", base_url=base_url, max_retries=0)
    calls = []
    for i, prompt in enumerate(("q1", "q2")):
        if _live_requested(i):
            answer = _force_live_stream(base_url, prompt)
            calls.append({"deltas": answer, "content": answer})
            continue
        deltas: list[str] = []
        argument_deltas: list[str] = []
        with client.chat.completions.stream(
            model="gpt-fidelity", messages=[{"role": "user", "content": prompt}]
        ) as stream:
            for event in stream:
                if event.type == "content.delta":
                    deltas.append(event.delta)
                elif event.type == "tool_calls.function.arguments.delta":
                    argument_deltas.append(event.arguments_delta)
            choice = stream.get_final_completion().choices[0]
        refs = choice.message.tool_calls or []
        _append("FIDELITY_SHAPE_LOG", json.dumps(
            {
                "content_deltas": deltas,
                "argument_deltas": argument_deltas,
                "arguments": [r.function.arguments for r in refs],
            }
        ))
        calls.append(
            {
                "deltas": "".join(deltas),
                "content": choice.message.content,
                "finish_reason": choice.finish_reason,
                "tool_calls": [
                    {
                        "id": r.id,
                        "name": r.function.name,
                        "arguments": json.loads(r.function.arguments),
                    }
                    for r in refs
                ],
            }
        )
    out["stream_helper"] = calls


def _force_live_stream(base_url: str, prompt: str) -> str:
    """One request to the server around the SDK, on a socket replay does not serve."""
    import http.client
    from urllib.parse import urlsplit

    url = urlsplit(base_url)
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=10)
    body = json.dumps({"messages": [{"role": "user", "content": prompt}]})
    conn.request("POST", f"{url.path}/chat/completions", body)
    text = conn.getresponse().read().decode()
    conn.close()
    events = [e for e in text.split("\n\n") if e.startswith("data: {")]
    return "".join(json.loads(e[6:])["choices"][0]["delta"].get("content", "") for e in events)


def _bedrock_client():  # type: ignore[no-untyped-def]
    import boto3
    from botocore.config import Config

    return boto3.client(
        "bedrock-runtime", region_name="eu-central-1",
        config=Config(retries={"total_max_attempts": 1}),
    )


def _bedrock_converse_stream(out: dict) -> None:
    """Two ``ConverseStream`` calls, every event written as botocore yields it."""
    client = _bedrock_client()
    calls = []
    for i, prompt in enumerate(("q1", "q2")):
        if _live_requested(i):
            calls.append(_force_live_converse(prompt))
            continue
        reply = client.converse_stream(
            modelId="fidelity.model-v1",
            messages=[{"role": "user", "content": [{"text": prompt}]}],
        )
        calls.append(list(reply["stream"]))
    out["bedrock_converse_stream"] = calls


def _bedrock_converse(out: dict) -> None:
    """Two ``Converse`` calls through boto3 to the harness's loopback server."""
    client = _bedrock_client()
    calls = []
    for i, prompt in enumerate(("q1", "q2")):
        if _live_requested(i):
            calls.append({"content": _force_live_converse(prompt)})
            continue
        reply = client.converse(
            modelId="fidelity.model-v1",
            messages=[{"role": "user", "content": [{"text": prompt}]}],
        )
        meta = reply["ResponseMetadata"]
        _append("FIDELITY_SHAPE_LOG", json.dumps({"headers": sorted(meta["HTTPHeaders"])}))
        calls.append(
            {
                "content": reply["output"]["message"]["content"],
                "stop_reason": reply["stopReason"],
                "request_id": meta.get("RequestId"),
                "latency_ms": reply["metrics"]["latencyMs"],
                "usage": reply["usage"],
            }
        )
    out["bedrock_converse"] = calls


def _force_live_converse(prompt: str) -> list:
    """One request to the server around boto3, on a socket replay does not serve."""
    import http.client
    from urllib.parse import urlsplit

    url = urlsplit(os.environ["AWS_ENDPOINT_URL_BEDROCK_RUNTIME"])
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=10)
    body = json.dumps({"messages": [{"role": "user", "content": [{"text": prompt}]}]})
    conn.request("POST", "/model/fidelity.model-v1/converse", body)
    reply = json.loads(conn.getresponse().read())
    conn.close()
    return reply["output"]["message"]["content"]


def _model_responses(out: dict) -> None:
    import openai

    http_client = httpx.Client(transport=httpx.MockTransport(_handler))
    client = openai.OpenAI(http_client=http_client, **_openai_kwargs())
    answers = []
    for i, prompt in enumerate(("q1", "q2")):
        if _live_requested(i):
            answers.append(_force_live(http_client, prompt))
            continue
        r = client.responses.create(model="gpt-fidelity", input=prompt)
        answers.append(r.output_text)
    out["model_responses"] = answers


def _net(out: dict) -> None:
    import socket

    port = int(os.environ["FIDELITY_SINK_PORT"])
    with socket.create_connection(("127.0.0.1", port), timeout=5):
        pass
    out["net"] = "connected"


def _child_net(out: dict) -> None:
    # A non-Python child: replay's in-process socket observer cannot see it.
    port = int(os.environ["FIDELITY_SINK_PORT"])
    proc = subprocess.run(
        ["bash", "-c", f"exec 3<>/dev/tcp/127.0.0.1/{port} && exec 3>&-"],
        capture_output=True,
        timeout=15,
        check=False,
    )
    out["child_net_rc"] = proc.returncode


def _py_child_net(out: dict) -> None:
    # A *Python* child: the support matrix says replay observes its connections (ADR-0304).
    port = int(os.environ["FIDELITY_SINK_PORT"])
    code = f"import socket; socket.create_connection(('127.0.0.1', {port}), timeout=5).close()"
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, timeout=30, check=False
    )
    out["py_child_net_rc"] = proc.returncode


def _file(out: dict, per_phase: bool = False) -> None:
    # per_phase: a new file each run (a timestamped report, say) -- not a repeat of
    # a recorded write, so the replay's file_effects check does not see it.
    name = f"ledger.{PHASE}.txt" if per_phase else "ledger.txt"
    path = os.path.join(os.environ["FIDELITY_OUTSIDE"], name)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("row\n")
    out["file"] = "written"


def _ollama(out: dict, path: str = "/api/chat") -> None:
    base = os.environ["OLLAMA_BASE_URL"]
    resp = httpx.post(
        f"{base}{path}",
        json={
            "model": "fidelity-model",
            "messages": [{"role": "user", "content": "q1"}],
            "stream": False,
        },
        timeout=10,
    )
    out["ollama"] = resp.json()["message"]["content"]


def _ollama_sdk(out: dict) -> None:
    """Two ``chat`` calls through the ``ollama`` SDK, the host taken from ``OLLAMA_HOST``.

    The second is streamed. Each chunk's ``created_at`` goes to a side log: replay is not
    expected to keep it, so it is not part of the outcome.
    """
    import ollama

    client = ollama.Client()
    model = "fidelity-sdk-model"
    calls: list = []
    if _live_requested(0):
        calls.append(_force_live_ollama(model, "q1"))
    else:
        tool = {
            "type": "function",
            "function": {
                "name": "get_weather",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
            },
        }
        reply = client.chat(
            model=model, messages=[{"role": "user", "content": "q1"}], tools=[tool], stream=False
        )
        calls.append(reply.model_dump(exclude_none=True))
    chunks = [
        chunk.model_dump(exclude_none=True)
        for chunk in client.chat(
            model=model, messages=[{"role": "user", "content": "q2"}], stream=True
        )
    ]
    _append("FIDELITY_SHAPE_LOG", json.dumps({"created_at": [c.pop("created_at") for c in chunks]}))
    calls.append(chunks)
    out["ollama_sdk"] = calls


def _force_live_ollama(model: str, prompt: str) -> dict:
    """One request to the server around the SDK, on a socket replay does not serve."""
    import http.client
    from urllib.parse import urlsplit

    url = urlsplit(os.environ["OLLAMA_HOST"])
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=10)
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "stream": False}
    conn.request("POST", "/api/chat", json.dumps(body))
    reply = json.loads(conn.getresponse().read())
    conn.close()
    return reply["message"]


def _openai_agents(out: dict) -> None:
    """One Agents SDK run over the Responses API: a function tool call, then the final text.

    The output holds what the application reads from the run. Item ids, the argument string
    and the token details go to a side log: replay is not expected to keep them.
    """
    from agents import (
        Agent,
        OpenAIResponsesModel,
        Runner,
        function_tool,
        set_tracing_disabled,
    )
    from openai import AsyncOpenAI

    from novafabric.adapters.openai_agents import wrap_tools

    set_tracing_disabled(True)  # the SDK's exporter would send traces to the provider

    @function_tool
    def double(x: int) -> dict:
        _append("FIDELITY_SENTINEL", f"{PHASE} double {x}")
        return {"v": x * 2}

    base_url = os.environ["FIDELITY_RESPONSES_URL"]
    client = AsyncOpenAI(api_key="sk-test-not-a-key", base_url=base_url, max_retries=0)
    agent = Agent(
        name="fidelity",
        model=OpenAIResponsesModel(model="gpt-fidelity", openai_client=client),
        tools=wrap_tools([double], {"double": "read-only"}),
    )
    result = Runner.run_sync(agent, "q1")
    items: list[dict] = []
    item_ids: list[str] = []
    arguments: list[str] = []
    for item in result.new_items:
        raw = item.raw_item
        if item.type == "message_output_item":
            items.append({"type": item.type, "text": raw.content[0].text})
            item_ids.append(raw.id)
        elif item.type == "tool_call_item":
            items.append(
                {
                    "type": item.type,
                    "name": raw.name,
                    "call_id": raw.call_id,
                    "arguments": json.loads(raw.arguments),
                }
            )
            item_ids.append(raw.id)
            arguments.append(raw.arguments)
        else:
            items.append({"type": item.type, "call_id": raw["call_id"], "output": item.output})
    usage = result.context_wrapper.usage
    _append("FIDELITY_SHAPE_LOG", json.dumps(
        {
            "item_ids": item_ids,
            "arguments": arguments,
            "cached_tokens": usage.input_tokens_details.cached_tokens,
            "reasoning_tokens": usage.output_tokens_details.reasoning_tokens,
        }
    ))
    out["openai_agents"] = {
        "final_output": result.final_output,
        "items": items,
        "response_ids": [r.response_id for r in result.raw_responses],
        "usage": {
            "requests": usage.requests,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "total_tokens": usage.total_tokens,
        },
    }
    if _live_requested(0):
        # Control: one request to the server around the SDK, its answer written out.
        out["openai_agents"]["direct"] = _force_live_responses(base_url)


def _google_adk(out: dict) -> None:
    """One ADK run: a function tool call, then the final text.

    ADK's model is a ``BaseLlm`` that sends each request through the ``openai`` SDK to a
    transport of this file, which logs the tool result the model received.
    """
    import asyncio
    from collections.abc import AsyncGenerator

    from google.adk.agents import LlmAgent
    from google.adk.models.base_llm import BaseLlm
    from google.adk.models.llm_request import LlmRequest
    from google.adk.models.llm_response import LlmResponse
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types
    from openai import AsyncOpenAI

    from novafabric.adapters.google_adk import make_tool_plugin

    def transport(request: httpx.Request) -> httpx.Response:
        received = [m["content"] for m in json.loads(request.content)["messages"]
                    if m["role"] == "tool"]
        _append("FIDELITY_MODEL_HITS", f"{PHASE} adk tool={received[-1] if received else 'none'}")
        message: dict = {"role": "assistant", "content": _answer("q2" if received else "q1")}
        if not received:
            arguments = json.dumps({"x": 21 if PHASE == "capture" else 99})
            function = {"name": "double", "arguments": arguments}
            message["tool_calls"] = [{"id": "call_fid_1", "type": "function", "function": function}]
        finish = "stop" if received else "tool_calls"
        return httpx.Response(200, json={
            "id": "chatcmpl-fidelity", "object": "chat.completion", "created": 0,
            "model": "gpt-fidelity",
            "choices": [{"index": 0, "finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })

    def double(x: int) -> dict:
        """Double a number."""
        _append("FIDELITY_SENTINEL", f"{PHASE} double {x}")
        return {"v": x * 2}

    def to_openai(part: types.Part, role: str | None) -> dict:
        if part.function_call:
            function = {"name": part.function_call.name,
                        "arguments": json.dumps(part.function_call.args)}
            call = {"id": part.function_call.id, "type": "function", "function": function}
            return {"role": "assistant", "content": None, "tool_calls": [call]}
        if part.function_response:
            return {"role": "tool", "tool_call_id": part.function_response.id,
                    "content": json.dumps(part.function_response.response)}
        return {"role": "assistant" if role == "model" else "user", "content": part.text}

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    client = AsyncOpenAI(api_key="sk-test-not-a-key", base_url="http://model.invalid/v1",
                         max_retries=0, http_client=http_client)
    tools = [{"type": "function", "function": {
        "name": "double", "description": "Double a number.",
        "parameters": {"type": "object", "properties": {"x": {"type": "integer"}}},
    }}]

    class OpenAIBacked(BaseLlm):
        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            reply = await client.chat.completions.create(
                model="gpt-fidelity", tools=tools,
                messages=[to_openai(p, c.role) for c in llm_request.contents
                          for p in c.parts or []],
            )
            message = reply.choices[0].message
            parts = [types.Part(text=message.content)]
            for c in message.tool_calls or []:
                call = types.FunctionCall(
                    id=c.id, name=c.function.name, args=json.loads(c.function.arguments)
                )
                parts.append(types.Part(function_call=call))
            yield LlmResponse(content=types.Content(role="model", parts=parts))

    async def run() -> list[dict]:
        # Control: without the plugin, ADK runs the tool itself.
        served = os.environ.get("FIDELITY_FORCE_LIVE_TOOL") != "1"
        plugins = [make_tool_plugin({"double": "read-only"})] if served else []
        sessions = InMemorySessionService()
        agent = LlmAgent(name="fidelity", model=OpenAIBacked(model="gpt-fidelity"), tools=[double])
        runner = Runner(app_name="fidelity", agent=agent, session_service=sessions, plugins=plugins)
        session = await sessions.create_session(app_name="fidelity", user_id="u")
        parts: list[dict] = []
        async for event in runner.run_async(
            user_id="u", session_id=session.id,
            new_message=types.Content(role="user", parts=[types.Part(text="q1")]),
        ):
            for p in (event.content.parts if event.content else None) or []:
                if p.function_call:
                    f = p.function_call
                    parts.append({"function_call": {"name": f.name, "args": f.args, "id": f.id}})
                elif p.function_response:
                    r = p.function_response
                    parts.append({"function_response": {
                        "name": r.name, "id": r.id, "response": r.response}})
                else:
                    parts.append({"text": p.text})
        return parts

    out["google_adk"] = asyncio.run(run())
    if _live_requested(0):
        # Control: one request to the transport itself; no replay seam sits there.
        direct = httpx.Request("POST", "http://direct/", json={"messages": []})
        body = json.loads(transport(direct).read())
        out["direct"] = body["choices"][0]["message"]["content"]


def _force_live_responses(base_url: str) -> str:
    """One request to the server on a socket replay does not serve."""
    import http.client
    from urllib.parse import urlsplit

    url = urlsplit(base_url)
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=10)
    conn.request("POST", f"{url.path}/responses", json.dumps({"input": "direct"}))
    reply = json.loads(conn.getresponse().read())
    conn.close()
    return reply["output"][0]["content"][0]["text"]


def _mcp_stdio(out: dict) -> None:
    import asyncio

    from mcp import ClientSession, StdioServerParameters, types
    from mcp.client.stdio import stdio_client

    server = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_mcp_server.py")
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            server,
            PHASE,
            os.environ["FIDELITY_MCP_MESSAGES"],
            os.environ["FIDELITY_SENTINEL"],
            os.environ.get("FIDELITY_MCP_SHAPE", "plain"),
        ],
    )

    async def run() -> list[dict]:
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            await session.list_tools()
            answers = []
            for text in ("q1", "q2"):
                result = await session.call_tool("echo", {"text": text})
                answers.append(
                    {
                        "text": result.content[0].text,
                        "isError": result.isError,
                        "structuredContent": result.structuredContent,
                    }
                )
            if os.environ.get("FIDELITY_MCP_EXTRA_LIVE") == "1":
                # Control: ``send_request`` is below ``call_tool``: replay refuses it as unmatched.
                call = types.CallToolRequestParams(name="echo", arguments={"text": "extra"})
                await session.send_request(
                    types.ClientRequest(types.CallToolRequest(params=call)),
                    types.CallToolResult,
                )
            return answers

    out["mcp_stdio"] = asyncio.run(run())


def _draw_app_sources(out: dict) -> None:
    import random
    import time
    import uuid

    import _app_sources  # beside this script, so on sys.path in both phases

    raw = os.environ.get("FIDELITY_CHANGED_SOURCES")
    if raw is None:
        changed = () if PHASE == "capture" else _app_sources.SOURCES
    else:
        changed = tuple(s for s in raw.split(",") if s)
    out["app_sources"] = _app_sources.draw(changed)
    reading = {"time_ns": time.time_ns(), "random": random.random(), "uuid4": str(uuid.uuid4())}
    _append("FIDELITY_STDLIB_DRAWS", json.dumps(reading))


# ── S22-S24: SDK errors, non-completed Responses, generic wire ───────────────


def _model_errors(out: dict) -> None:
    """S22: a 429 the SDK raises (no retries), caught by the workload, then a successful call."""
    import openai

    def handler(request: httpx.Request) -> httpx.Response:
        prompt = _prompt(json.loads(request.content))
        if prompt != "q1":
            return _handler(request)
        _append("FIDELITY_MODEL_HITS", f"{PHASE} openai {request.url.path} {prompt}")
        return httpx.Response(
            429,
            json={"error": {"message": f"{_answer(prompt)} limited", "type": "requests",
                            "code": "rate_limit_exceeded", "param": None}},
            headers={"retry-after-ms": "1", "x-request-id": "req-fid-429"},
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = openai.OpenAI(http_client=http_client, max_retries=0, **_openai_kwargs())
    calls = []
    for i, prompt in enumerate(("q1", "q2")):
        if _live_requested(i):
            calls.append({"content": _force_live(http_client, "live")})
            continue
        try:
            r = client.chat.completions.create(
                model="gpt-fidelity", messages=[{"role": "user", "content": prompt}]
            )
        except openai.RateLimitError as exc:
            calls.append(
                {
                    "error": type(exc).__name__,
                    "status": exc.status_code,
                    "request_id": exc.request_id,
                    "code": exc.code,
                    "retry_after_ms": exc.response.headers.get("retry-after-ms"),
                }
            )
        else:
            calls.append({"content": r.choices[0].message.content})
    out["model_errors"] = calls


def _response_body(status: str, text: str, **over: object) -> dict:
    output = [
        {
            "type": "message",
            "id": "msg-fidelity",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}],
        }
    ]
    return {
        "id": "resp-fidelity",
        "object": "response",
        "created_at": 0,
        "model": "gpt-fidelity",
        "status": status,
        "output": output if text else [],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "error": None,
        "incomplete_details": None,
        "usage": None,
        **over,
    }


def _status_handler(request: httpx.Request) -> httpx.Response:
    prompt = _prompt(json.loads(request.content))
    _append("FIDELITY_MODEL_HITS", f"{PHASE} openai {request.url.path} {prompt}")
    if prompt == "q1":
        error = {"code": "server_error", "message": "registered failure"}
        return httpx.Response(200, json=_response_body("failed", "", error=error))
    if prompt == "q2":
        details = {"reason": "max_output_tokens"}
        body = _response_body("incomplete", _answer(prompt), incomplete_details=details)
        return httpx.Response(200, json=body)
    events = [
        {"type": "response.created", "sequence_number": 0,
         "response": _response_body("in_progress", "")},
        {"type": "response.output_text.delta", "sequence_number": 1, "item_id": "msg-fidelity",
         "output_index": 0, "content_index": 0, "delta": _answer(prompt), "logprobs": []},
        {"type": "error", "sequence_number": 2, "code": "server_error",
         "message": "registered stream failure", "param": None},
    ]
    payload = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx.Response(
        200, content=payload.encode(), headers={"content-type": "text/event-stream"}
    )


def _responses_status(out: dict) -> None:
    """S23: a failed and an incomplete Response, then a stream that delivers an ``error`` event."""
    import openai

    http_client = httpx.Client(transport=httpx.MockTransport(_status_handler))
    client = openai.OpenAI(http_client=http_client, max_retries=0, **_openai_kwargs())
    calls = []
    for i, prompt in enumerate(("q1", "q2")):
        if _live_requested(i):
            fallback = httpx.Client(transport=httpx.MockTransport(_handler))
            calls.append({"text": _force_live(fallback, "live")})
            continue
        r = client.responses.create(model="gpt-fidelity", input=prompt)
        calls.append(
            {
                "status": r.status,
                "error_code": r.error.code if r.error else None,
                "incomplete_reason": r.incomplete_details.reason if r.incomplete_details else None,
                "text": r.output_text,
            }
        )
    types, text, code = [], "", None
    for event in client.responses.create(model="gpt-fidelity", input="q3", stream=True):
        types.append(event.type)
        if event.type == "response.output_text.delta":
            text += event.delta
        elif event.type == "error":
            code = event.code
    # What the doc promises after an ``error`` event: the delivered text, that event, no terminal
    # one. The full event list goes to a side log, compared between capture and replay.
    _append("FIDELITY_SHAPE_LOG", json.dumps(types))
    calls.append(
        {
            "text": text,
            "last_event": types[-1],
            "completed": "response.completed" in types,
            "error_code": code,
        }
    )
    out["responses_status"] = calls


def _wire_handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    prompt = _prompt(body)
    _append("FIDELITY_MODEL_HITS", f"{PHASE} wire {request.url.path} {prompt}")
    head, tail = _answer(prompt).split(":", 1)
    if body.get("stream"):
        return _sse([{"choices": [{"delta": {"content": p}}]} for p in (head, f":{tail}")])
    return httpx.Response(200, json={"choices": [{"message": {"content": _answer(prompt)}}]})


def _generic_wire(out: dict) -> None:
    """S24: raw ``httpx`` to a registry model host with no SDK, one plain and one SSE reply."""
    url = "https://api.mistral.ai/v1/chat/completions"
    headers = {"authorization": "Bearer not-a-key"}
    client = httpx.Client(transport=httpx.MockTransport(_wire_handler))
    calls = []
    for i, prompt in enumerate(("q1", "q2")):
        if _live_requested(i):
            fallback = httpx.Client(transport=httpx.MockTransport(_handler))
            calls.append({"content": _force_live(fallback, "live")})
            continue
        body = {"model": "mistral-fidelity", "messages": [{"role": "user", "content": prompt}]}
        if prompt == "q1":
            r = client.post(url, json=body, headers=headers)
            content = r.json()["choices"][0]["message"]["content"]
            calls.append({"status": r.status_code, "content": content})
            continue
        with client.stream("POST", url, json={**body, "stream": True}, headers=headers) as r:
            deltas = [
                json.loads(line[6:])["choices"][0]["delta"]["content"]
                for line in r.iter_lines()
                if line.startswith("data: ") and line != "data: [DONE]"
            ]
        calls.append({"status": r.status_code, "deltas": deltas})
    out["generic_wire"] = calls


def main() -> int:
    if PHASE != "capture" and os.environ.get("FIDELITY_EXIT_EARLY") == "1":
        return 0  # control: started (see the marker), then did nothing at all
    out: dict = {}
    for step in STEPS:
        if step == "model":
            _model(out)
        elif step == "model_async":
            _model_async(out)
        elif step == "model_stream":
            _model_stream(out)
        elif step == "model_responses":
            _model_responses(out)
        elif step == "model_errors":
            _model_errors(out)
        elif step == "responses_status":
            _responses_status(out)
        elif step == "generic_wire":
            _generic_wire(out)
        elif step == "stream_helper":
            _stream_helper(out)
        elif step == "ollama_sdk":
            _ollama_sdk(out)
        elif step == "openai_agents":
            _openai_agents(out)
        elif step == "google_adk":
            _google_adk(out)
        elif step == "bedrock_converse":
            _bedrock_converse(out)
        elif step == "bedrock_converse_stream":
            _bedrock_converse_stream(out)
        elif step == "tool":
            out["tool"] = lookup(21)
        elif step == "net":
            _net(out)
        elif step == "child_net":
            _child_net(out)
        elif step == "py_child_net":
            _py_child_net(out)
        elif step == "file":
            _file(out)
        elif step == "file_per_phase":
            _file(out, per_phase=True)
        elif step == "file_replay_only":  # control: nothing recorded to repeat
            if PHASE != "capture":
                _file(out, per_phase=True)
                del out["file"]  # the output stays what the capture wrote
        elif step == "mcp_stdio":
            _mcp_stdio(out)
        elif step == "anthropic":
            _anthropic(out)
        elif step == "app_sources":
            _draw_app_sources(out)
        elif step == "ollama":
            _ollama(out)
        elif step == "ollama_embed":  # runs a model; not a surface replay serves
            _ollama(out, "/api/embed")
        elif step not in ("exit1", "openai_agents_tool", "google_adk_tool"):  # a claim only; nothing to run
            raise SystemExit(f"unknown step {step!r}")
    if os.environ.get("FIDELITY_MUTATE_OUTPUT") == "1":
        out["mutated"] = True  # control: the outcome oracle must notice
    with open(os.environ["AGENT_OUT"], "w", encoding="utf-8") as fh:
        json.dump(out, fh, sort_keys=True)
    rc = 1 if "exit1" in STEPS else 0
    _append("FIDELITY_MARKERS", f"end {PHASE} rc={rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
