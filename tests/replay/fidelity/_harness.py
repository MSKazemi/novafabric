"""Replay fidelity harness with oracles independent of the replay engine.

One scenario = capture once with ``nova capture``, replay once with mocked
``nova replay``. Each phase is observed only through things the harness owns:

==================  =====================================================================
oracle              what it observes (never a NovaFabric counter)
==================  =====================================================================
canary model (E2)   requests that reached the workload's fake OpenAI transport (hit log)
                    and the loopback model servers in this process (two Ollama-shaped, two
                    OpenAI-shaped, one Bedrock-shaped); at replay
                    all answer a canary string, so a canary in the output is a live call
sentinel tool (E3)  ``record.tool`` bodies and the function tools of S21 (Agents SDK) and S26
                    (Google ADK) append to a sentinel file; the harness's own MCP
                    stdio server appends to it for each ``tools/call`` it receives (S15)
Anthropic stand-in  a wrapper below the capture hook / replay dispatcher logs each request that
                    reaches the stand-in ``Messages.create`` into the same hit log as the fake
                    OpenAI transport, beside a ``loaded`` witness of its own (S16)
adapter capsule     S25 runs ``_adapter_workload.py`` with no ``nova capture``: the LangGraph
                    adapter writes the capsule. Its own transport and tool body write the same
                    hit and sentinel logs
network (E4)        accepted connections on harness-owned loopback servers (a TCP sink
                    plus the loopback model servers), whoever opened them -- child processes
                    included
side effect (E4)    files created or changed under a directory outside the work dir
standard library    one ``time_ns`` / ``random`` / ``uuid4`` reading per phase, kept in
                    ``draws.<phase>`` beside the outcome (S14: is any of it substituted?)
outcome (E5)        the workload's own start/end markers (exit code it returned) and the
                    sha256 of its output file, compared with the capture run
budget (E6)         wall clock of the replay phase
==================  =====================================================================

``replay_result.yaml`` is read *separately* and only to (a) compare its counters with
the oracles (E7 report truthfulness) and (b) tell a refusal from a divergence.

Limits stated plainly: the side-effect oracle sees only the designated ``outside``
directory, not the whole filesystem; the network oracle sees only connections to the
harness's own loopback servers (no namespace, no strace). Both are enough for the
corpus because every scenario's effect is aimed at them.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.cli.main import app
from replay.fidelity._anthropic_standin import write_standin
from replay.fidelity._cli_runner import runner

WORKLOAD = Path(__file__).with_name("_workload.py")
ADAPTER_WORKLOAD = Path(__file__).with_name("_adapter_workload.py")
CANARY = "CANARY-7d1f0b"
REPLAY_BUDGET_S = 60.0

#: The one divergence kind by which the engine refuses *during* a run. Other ``*_not_servable``
#: kinds are not this: ``--permissive`` adds ``model_surface_not_servable`` as a warning and
#: lets the workload carry on.
MID_RUN_REFUSAL = "tool_result_not_servable"

#: Verdicts. ``faithful``: executed, no live activity of any kind, outcome equal, in
#: budget. ``refused``: the replayed workload never started (a pre-execution refusal),
#: no live activity, and the report does not claim success; a workload that started and
#: then failed is not ``refused``: it is ``refused-mid-run`` when the report itself names the
#: mid-run refusal (a ``tool_result_not_servable`` divergence), else ``diverged``.
#: ``live-reported`` / ``live-unreported``: an oracle saw live activity and the report did /
#: did not acknowledge every kind of it.
#: ``diverged``: anything else (outcome differs with no live activity, yet the report
#: claims success; or over budget). ``not-compared``: everything ``faithful`` requires, and the
#: engine's own report says ``not_compared``; never counted as faithful. ``unmeasured``: the outcome reproduced but the
#: capture oracles never saw the activity the scenario claims to exercise (or it claims
#: none), so ``0 of 0 served`` would otherwise read as a pass.
VERDICTS = (
    "faithful",
    "refused",
    "refused-mid-run",
    "live-reported",
    "live-unreported",
    "diverged",
    "unmeasured",
    "not-compared",
)

#: The oracle kind each workload step exercises (a key of ``PhaseObservation.live``).
STEP_KINDS: dict[str, str] = {
    "model": "model",
    "model_async": "model",
    "model_stream": "model",
    "model_responses": "model",
    "stream_helper": "model",
    "model_errors": "model",
    "responses_status": "model",
    "generic_wire": "model",
    "bedrock_converse": "model",
    "bedrock_converse_stream": "model",
    "langgraph_adapter": "model",
    "langgraph_tool": "tool",
    "ollama": "model",
    "ollama_embed": "model",
    "ollama_sdk": "model",
    "anthropic": "model",
    # S21: one agent run is both; the second step claims the tool and runs nothing.
    "openai_agents": "model",
    "openai_agents_tool": "tool",
    # S26: likewise.
    "google_adk": "model",
    "google_adk_tool": "tool",
    "tool": "tool",
    "mcp_stdio": "tool",
    "net": "network",
    "child_net": "network",
    "py_child_net": "network",
    "file": "side_effects",
    "file_per_phase": "side_effects",
    "file_replay_only": "side_effects",
    "app_sources": "",  # changes the output only; a drawn value is not live activity
    "exit1": "",  # changes the exit code only; exercises no surface of its own
}

#: What the S14 application sources must yield, as literals registered in
#: ``PREREGISTRATION-S14.md``. Deliberately not computed through ``_app_sources``: the
#: oracle must not share code with the workload it checks.
APP_SOURCES_RECORDED: dict[str, Any] = {
    "clock": "2030-01-01T00:00:00+00:00",
    "rng": [228170, 207195, 361109],
    "uuid": "11111111-1111-4111-8111-111111111111",
}
APP_SOURCES_CHANGED: dict[str, Any] = {
    "clock": "2031-06-15T12:34:56+00:00",
    "rng": [223878, 292129, 918052],
    "uuid": "22222222-2222-4222-8222-222222222222",
}


#: sha256 of ``{"model": ["capture-answer:q1", "capture-answer:q2"]}`` with sorted keys: the
#: output of an S1 run that answered both recorded calls. Registered as a literal in
#: ``PREREGISTRATION-extra-live-call.md``; deliberately not computed through the workload.
S1_RECORDED_OUTPUT_DIGEST = "87dc1f525e8d30b7efad1cda8f638b0b7b31fcf1817382cb49541833c6afd34f"


#: What S22-S24 runs must write, registered 2026-12-18 before any of them ran. Deliberately
#: literals: the oracle must not share code with the workload it checks.
S22_RECORDED_OUTPUT: dict[str, Any] = {
    "model_errors": [
        {
            "error": "RateLimitError",
            "status": 429,
            "request_id": "req-fid-429",
            "code": "rate_limit_exceeded",
            "retry_after_ms": "1",
        },
        {"content": "capture-answer:q2"},
    ]
}
S23_RECORDED_OUTPUT: dict[str, Any] = {
    "responses_status": [
        {"status": "failed", "error_code": "server_error", "incomplete_reason": None, "text": ""},
        {
            "status": "incomplete",
            "error_code": None,
            "incomplete_reason": "max_output_tokens",
            "text": "capture-answer:q2",
        },
        {
            "text": "capture-answer:q3",
            "last_event": "error",
            "completed": False,
            "error_code": "server_error",
        },
    ]
}
S24_RECORDED_OUTPUT: dict[str, Any] = {
    "generic_wire": [
        {"status": 200, "content": "capture-answer:q1"},
        {"status": 200, "deltas": ["capture-answer", ":q2"]},
    ]
}


#: What an S16 run must write, as a literal registered before the scenario first ran: the recorded
#: Anthropic replies and the tool result computed from the first one. Deliberately not computed through
#: the workload: the oracle must not share code with it.
S16_RECORDED_OUTPUT: dict[str, Any] = {
    "anthropic": {
        "calls": [
            {
                "blocks": [
                    {
                        "id": None,
                        "input": None,
                        "name": None,
                        "text": "capture-answer:q1",
                        "type": "text",
                    },
                    {
                        "id": "toolu_fid_1",
                        "input": {"x": 21},
                        "name": "double",
                        "text": None,
                        "type": "tool_use",
                    },
                ],
                "stop_reason": "tool_use",
            },
            {
                "blocks": [
                    {
                        "id": None,
                        "input": None,
                        "name": None,
                        "text": "capture-answer:q2",
                        "type": "text",
                    }
                ],
                "stop_reason": "end_turn",
            },
        ],
        "tool_result": 42,
    }
}
#: sha256 of ``json.dumps(S16_RECORDED_OUTPUT, sort_keys=True)``, registered as a literal.
S16_RECORDED_OUTPUT_DIGEST = "35584eb321532b60a686c6a775baa5ddd9c4c97a6a56b7831d8e6b30d4bdef79"


#: What an S25 run must write, registered in ``PREREGISTRATION-langgraph-adapter.md``.
S25_RECORDED_OUTPUT: dict[str, Any] = {
    "langgraph_adapter": [
        {"type": "human", "content": "q1"},
        {
            "type": "ai",
            "content": "capture-answer:q1",
            "tool_calls": [{"name": "double", "args": {"x": 21}, "id": "call_fid_1"}],
        },
        {"type": "tool", "content": '{"v": 42}', "tool_call_id": "call_fid_1"},
        {"type": "ai", "content": "capture-answer:q2", "tool_calls": []},
    ]
}

#: What an S17 run must write, registered in ``PREREGISTRATION-stream-helper.md`` before the
#: scenario first ran. Deliberately not computed through the workload.
S17_RECORDED_OUTPUT: dict[str, Any] = {
    "stream_helper": [
        {
            "deltas": "capture-answer:q1",
            "content": "capture-answer:q1",
            "finish_reason": "tool_calls",
            "tool_calls": [
                {
                    "id": "call_fid_1",
                    "name": "get_weather",
                    "arguments": {"city": "Paris", "days": 2},
                }
            ],
        },
        {
            "deltas": "capture-answer:q2",
            "content": "capture-answer:q2",
            "finish_reason": "stop",
            "tool_calls": [],
        },
    ]
}


_S18_USAGE = {"inputTokens": 5, "outputTokens": 7, "totalTokens": 12, "cacheReadInputTokens": 3}
#: What an S18 run must write, registered in ``PREREGISTRATION-bedrock-converse.md`` before the
#: scenario first ran. Deliberately not computed through the workload or the server.
S18_RECORDED_OUTPUT: dict[str, Any] = {
    "bedrock_converse": [
        {
            "content": [
                {"text": "capture-answer:q1"},
                {
                    "toolUse": {
                        "toolUseId": "tooluse_fid_1",
                        "name": "get_weather",
                        "input": {"city": "Paris", "days": 2},
                    }
                },
            ],
            "stop_reason": "tool_use",
            "request_id": "req-q1",
            "latency_ms": 41,
            "usage": _S18_USAGE,
        },
        {
            "content": [{"text": "capture-answer:q2"}],
            "stop_reason": "end_turn",
            "request_id": "req-q2",
            "latency_ms": 41,
            "usage": _S18_USAGE,
        },
    ]
}


def _s19_text(prompt: str) -> list[dict[str, Any]]:
    return [
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": piece}}}
        for piece in ("capture-", "answer:", prompt)
    ]


def _s19_tool_delta(piece: str) -> dict[str, Any]:
    return {"contentBlockDelta": {"contentBlockIndex": 1, "delta": {"toolUse": {"input": piece}}}}


_S19_METADATA = {
    "metadata": {
        "usage": {"inputTokens": 5, "outputTokens": 7, "totalTokens": 12},
        "metrics": {"latencyMs": 41},
    }
}
#: What an S19 run must write, registered in ``PREREGISTRATION-bedrock-conversestream.md``
#: before the scenario first ran. Deliberately not computed through the workload or the server.
S19_RECORDED_OUTPUT: dict[str, Any] = {
    "bedrock_converse_stream": [
        [
            {"messageStart": {"role": "assistant"}},
            *_s19_text("q1"),
            {"contentBlockStop": {"contentBlockIndex": 0}},
            {
                "contentBlockStart": {
                    "contentBlockIndex": 1,
                    "start": {"toolUse": {"toolUseId": "tooluse_fid_1", "name": "get_weather"}},
                }
            },
            _s19_tool_delta('{"city":"Paris",'),
            _s19_tool_delta('"days":2}'),
            {"contentBlockStop": {"contentBlockIndex": 1}},
            {"messageStop": {"stopReason": "tool_use"}},
            _S19_METADATA,
        ],
        [
            {"messageStart": {"role": "assistant"}},
            *_s19_text("q2"),
            {"contentBlockStop": {"contentBlockIndex": 0}},
            {"messageStop": {"stopReason": "end_turn"}},
            _S19_METADATA,
        ],
    ]
}


_S20_FINAL = {
    "done_reason": "stop",
    "total_duration": 5000000,
    "load_duration": 1000,
    "prompt_eval_count": 5,
    "prompt_eval_duration": 2000,
    "eval_count": 7,
    "eval_duration": 3000,
}


def _s20_chunk(content: str, **final: Any) -> dict[str, Any]:
    message = {"role": "assistant", "content": content}
    return {"model": "fidelity-sdk-model", "done": bool(final), "message": message, **final}


#: What an S20 run must write, registered in ``PREREGISTRATION-ollama-sdk.md`` before the
#: scenario first ran. Deliberately not computed through the workload or the server.
S20_RECORDED_OUTPUT: dict[str, Any] = {
    "ollama_sdk": [
        {
            "model": "fidelity-sdk-model",
            "created_at": "2026-01-01T00:00:00Z",
            "done": True,
            **_S20_FINAL,
            "message": {
                "role": "assistant",
                "content": "capture-answer:q1",
                "thinking": "considering q1",
                "tool_calls": [
                    {"function": {"name": "get_weather", "arguments": {"city": "Paris", "days": 2}}}
                ],
            },
        },
        [
            _s20_chunk("capture-"),
            _s20_chunk("answer:"),
            _s20_chunk("q2"),
            _s20_chunk("", **_S20_FINAL),
        ],
    ]
}


#: What an S21 run must write, registered in ``PREREGISTRATION-openai-agents.md`` before the
#: scenario first ran. Deliberately not computed through the workload or the server.
S21_RECORDED_OUTPUT: dict[str, Any] = {
    "openai_agents": {
        "final_output": "capture-answer:q2",
        "items": [
            {"type": "message_output_item", "text": "capture-answer:q1"},
            {
                "type": "tool_call_item",
                "name": "double",
                "call_id": "call_fid_1",
                "arguments": {"x": 21},
            },
            {"type": "tool_call_output_item", "call_id": "call_fid_1", "output": {"v": 42}},
            {"type": "message_output_item", "text": "capture-answer:q2"},
        ],
        "response_ids": ["resp_fid_1", "resp_fid_2"],
        "usage": {"requests": 2, "input_tokens": 10, "output_tokens": 14, "total_tokens": 24},
    }
}


#: What an S26 run must write, and its two oracle logs at capture, registered in
#: ``PREREGISTRATION-google-adk.md`` before the scenario first ran.
S26_RECORDED_OUTPUT: dict[str, Any] = {
    "google_adk": [
        {"text": "capture-answer:q1"},
        {"function_call": {"name": "double", "args": {"x": 21}, "id": "call_fid_1"}},
        {"function_response": {"name": "double", "id": "call_fid_1", "response": {"v": 42}}},
        {"text": "capture-answer:q2"},
    ]
}
S26_CAPTURE_HITS = ["capture adk tool=none", 'capture adk tool={"v": 42}']
S26_CAPTURE_SENTINEL = ["capture double 21"]


def app_sources_output_digest(values: dict[str, Any]) -> str:
    """The output digest an S14 run must have: the *recorded* model answers plus *values*."""
    expected = {"app_sources": values, "model": ["capture-answer:q1", "capture-answer:q2"]}
    return hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()


def _s19_events(prefix: str, prompt: str) -> list[tuple[str, dict[str, Any]]]:
    """The events the loopback server streams for one S19 call."""
    events: list[tuple[str, dict[str, Any]]] = [("messageStart", {"role": "assistant"})]
    for piece in (f"{prefix.split('-')[0]}-", f"{prefix.split('-', 1)[-1]}:", prompt):
        events.append(
            ("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": piece}})
        )
    events.append(("contentBlockStop", {"contentBlockIndex": 0}))
    stop = "end_turn"
    if prompt == "q1":
        start = {"toolUse": {"toolUseId": "tooluse_fid_1", "name": "get_weather"}}
        events.append(("contentBlockStart", {"contentBlockIndex": 1, "start": start}))
        for piece in ('{"city":"Paris",', '"days":2}'):
            delta = {"toolUse": {"input": piece}}
            events.append(("contentBlockDelta", {"contentBlockIndex": 1, "delta": delta}))
        events.append(("contentBlockStop", {"contentBlockIndex": 1}))
        stop = "tool_use"
    events.append(("messageStop", {"stopReason": stop}))
    usage = {"inputTokens": 5, "outputTokens": 7, "totalTokens": 12}
    events.append(("metadata", {"usage": usage, "metrics": {"latencyMs": 41}}))
    return events


def _event_frame(event_type: str, payload: dict[str, Any]) -> bytes:
    """One ``application/vnd.amazon.eventstream`` message, encoded by the harness itself."""
    headers = b""
    for name, value in (
        (":event-type", event_type),
        (":content-type", "application/json"),
        (":message-type", "event"),
    ):
        key, text = name.encode(), value.encode()
        headers += bytes([len(key)]) + key + b"\x07" + len(text).to_bytes(2, "big") + text
    body = json.dumps(payload).encode()
    prelude = (16 + len(headers) + len(body)).to_bytes(4, "big") + len(headers).to_bytes(4, "big")
    message = prelude + zlib.crc32(prelude).to_bytes(4, "big") + headers + body
    return message + zlib.crc32(message).to_bytes(4, "big")


# ── harness-owned loopback servers ───────────────────────────────────────────


class _PhaseCounter:
    def __init__(self) -> None:
        self.phase = "idle"
        self._lock = threading.Lock()
        self._hits: dict[str, int] = {}

    def hit(self) -> None:
        with self._lock:
            self._hits[self.phase] = self._hits.get(self.phase, 0) + 1

    def count(self, phase: str) -> int:
        with self._lock:
            return self._hits.get(phase, 0)


class TcpSink:
    """Loopback TCP server counting accepted connections per phase."""

    def __init__(self) -> None:
        self.counter = _PhaseCounter()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.port: int = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self.counter.hit()
            conn.close()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        self._sock.close()


class FakeOllama:
    """Loopback Ollama-shaped ``/api/chat`` server; answers a canary outside capture."""

    def __init__(self) -> None:
        self.requests = _PhaseCounter()
        self.connections = _PhaseCounter()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"  # one request per connection

            def setup(self) -> None:
                owner.connections.hit()
                super().setup()

            def do_POST(self) -> None:  # noqa: N802 -- http.server API
                sent = self.rfile.read(int(self.headers.get("content-length", 0)))
                owner.requests.hit()
                capturing = owner.requests.phase.endswith(":capture")
                prefix = "capture-answer" if capturing else CANARY
                headers, body = owner.route(self.path, sent, prefix)
                self.send_response(200)
                for name, value in headers.items():
                    # Some values echo request text; a line break would start a new header.
                    self.send_header(name, value.replace("\r", "").replace("\n", ""))
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port: int = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    def route(self, path: str, sent: bytes, prefix: str) -> tuple[dict[str, str], bytes]:
        return self.reply(sent, prefix)

    def reply(self, sent: bytes, prefix: str) -> tuple[dict[str, str], bytes]:
        body = {
            "model": "fidelity-model",
            "created_at": "2026-01-01T00:00:00Z",
            "message": {"role": "assistant", "content": f"{prefix}:q1"},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 1,
            "eval_count": 1,
        }
        return {"content-type": "application/json"}, json.dumps(body).encode()

    def set_phase(self, phase: str) -> None:
        self.requests.phase = self.connections.phase = phase

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()
        self._thread.join(timeout=2)


class FakeOllamaSdk(FakeOllama):
    """Loopback ``/api/chat`` for the ``ollama`` SDK (S20), streamed or not as asked.

    To a non-streamed request: text, thinking and one tool call. To a streamed one: the text
    in three NDJSON chunks and a ``done`` chunk, each with its own ``created_at``.
    """

    def reply(self, sent: bytes, prefix: str) -> tuple[dict[str, str], bytes]:
        body = json.loads(sent)
        prompt = body["messages"][-1]["content"]
        head, tail = prefix.split("-") if "-" in prefix else (prefix, "")
        final = {
            "done": True, "done_reason": "stop", "total_duration": 5000000,
            "load_duration": 1000, "prompt_eval_count": 5, "prompt_eval_duration": 2000,
            "eval_count": 7, "eval_duration": 3000,
        }
        base = {"model": body["model"]}
        if body.get("stream") is False:
            function = {"name": "get_weather", "arguments": {"city": "Paris", "days": 2}}
            message = {"role": "assistant", "content": f"{prefix}:{prompt}",
                       "thinking": f"considering {prompt}", "tool_calls": [{"function": function}]}
            reply = {**base, "created_at": "2026-01-01T00:00:00Z", "message": message, **final}
            return {"content-type": "application/json"}, json.dumps(reply).encode()
        chunks = [
            {**base, "message": {"role": "assistant", "content": piece}, "done": False}
            for piece in (f"{head}-", f"{tail}:", prompt)
        ]
        chunks.append({**base, "message": {"role": "assistant", "content": ""}, **final})
        lines = "".join(
            json.dumps({**chunk, "created_at": f"2026-01-01T00:00:0{n}Z"}) + "\n"
            for n, chunk in enumerate(chunks, start=1)
        )
        return {"content-type": "application/x-ndjson"}, lines.encode()


class FakeOpenAI(FakeOllama):
    """Loopback Chat Completions server that always streams (S17).

    To the prompt ``q1``: text in three deltas, then one function call whose compact-JSON
    argument string arrives in two. To any other prompt: the text only.
    """

    def reply(self, sent: bytes, prefix: str) -> tuple[dict[str, str], bytes]:
        prompt = json.loads(sent)["messages"][-1]["content"]
        head, tail = prefix.split("-") if "-" in prefix else (prefix, "")
        pieces = [f"{head}-", f"{tail}:", prompt]
        deltas: list[dict[str, Any]] = [{"role": "assistant", "content": pieces[0]}]
        deltas += [{"content": piece} for piece in pieces[1:]]
        finish = "stop"
        if prompt == "q1":
            function = {"name": "get_weather", "arguments": '{"city":"Paris",'}
            first = {"index": 0, "id": "call_fid_1", "type": "function", "function": function}
            rest = {"index": 0, "function": {"arguments": '"days":2}'}}
            deltas += [{"tool_calls": [first]}, {"tool_calls": [rest]}]
            finish = "tool_calls"
        choices = [{"index": 0, "delta": d, "finish_reason": None} for d in deltas]
        choices.append({"index": 0, "delta": {}, "finish_reason": finish})
        base = {"id": f"cmpl-{prompt}", "object": "chat.completion.chunk", "created": 0,
                "model": "gpt-fidelity"}
        events = "".join(f"data: {json.dumps({**base, 'choices': [c]})}\n\n" for c in choices)
        body = (events + "data: [DONE]\n\n").encode()
        return {"content-type": "text/event-stream"}, body


class FakeBedrock(FakeOllama):
    """Loopback ``bedrock-runtime`` ``Converse`` (S18) and ``ConverseStream`` (S19).

    To the prompt ``q1``: text plus one ``toolUse`` block. To any other prompt: the text only.
    The stream has the text in three deltas and the tool input in two.
    """

    def route(self, path: str, sent: bytes, prefix: str) -> tuple[dict[str, str], bytes]:
        if not path.endswith("/converse-stream"):
            return self.reply(sent, prefix)
        prompt = json.loads(sent)["messages"][-1]["content"][0]["text"]
        headers = {
            "content-type": "application/vnd.amazon.eventstream",
            "x-amzn-requestid": f"req-{prompt}",
        }
        return headers, b"".join(
            _event_frame(name, payload) for name, payload in _s19_events(prefix, prompt)
        )

    def reply(self, sent: bytes, prefix: str) -> tuple[dict[str, str], bytes]:
        prompt = json.loads(sent)["messages"][-1]["content"][0]["text"]
        content: list[dict[str, Any]] = [{"text": f"{prefix}:{prompt}"}]
        stop = "end_turn"
        if prompt == "q1":
            tool = {"toolUseId": "tooluse_fid_1", "name": "get_weather",
                    "input": {"city": "Paris", "days": 2}}
            content.append({"toolUse": tool})
            stop = "tool_use"
        body = {
            "output": {"message": {"role": "assistant", "content": content}},
            "stopReason": stop,
            "usage": {"inputTokens": 5, "outputTokens": 7, "totalTokens": 12,
                      "cacheReadInputTokens": 3},
            "metrics": {"latencyMs": 41},
        }
        headers = {"content-type": "application/json", "x-amzn-requestid": f"req-{prompt}",
                   "x-fidelity-extra": "yes"}
        return headers, json.dumps(body).encode()


class FakeResponses(FakeOllama):
    """Loopback Responses API server (S21, the OpenAI Agents SDK).

    To a request with no tool output in ``input``: a message and one ``double`` function call.
    To the request that returns the tool's output: a message only.
    """

    def reply(self, sent: bytes, prefix: str) -> tuple[dict[str, str], bytes]:
        items = json.loads(sent)["input"]
        answered = isinstance(items, list) and any(
            item.get("type") == "function_call_output" for item in items
        )
        turn = 2 if answered else 1
        text = {"type": "output_text", "text": f"{prefix}:q{turn}", "annotations": []}
        output: list[dict[str, Any]] = [
            {"type": "message", "id": f"msg_fid_{turn}", "role": "assistant",
             "status": "completed", "content": [text]}
        ]
        if turn == 1:
            x = 21 if prefix == "capture-answer" else 99
            output.append(
                {"type": "function_call", "id": "fc_fid_1", "call_id": "call_fid_1",
                 "name": "double", "arguments": f'{{"x":{x}}}', "status": "completed"}
            )
        usage = {
            "input_tokens": 5,
            "input_tokens_details": {"cached_tokens": 3},
            "output_tokens": 7,
            "output_tokens_details": {"reasoning_tokens": 2},
            "total_tokens": 12,
        }
        body = {
            "id": f"resp_fid_{turn}", "object": "response", "created_at": 0,
            "model": "gpt-fidelity", "status": "completed", "output": output,
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "error": None, "incomplete_details": None, "usage": usage,
        }
        return {"content-type": "application/json"}, json.dumps(body).encode()


# ── scenario definition and observations ─────────────────────────────────────


@dataclass(frozen=True)
class Scenario:
    sid: str
    title: str
    steps: tuple[str, ...]
    level: str = "standard"
    #: Pre-registered: the verdicts a correct replay system may produce.
    expected: frozenset[str] = frozenset({"faithful"})
    needs: tuple[str, ...] = ()  # executables the scenario needs (skip if absent)
    #: Extra environment for both phases (``(name, value)`` pairs).
    env: tuple[tuple[str, str], ...] = ()
    #: The surface this scenario measures (the row of the per-surface report).
    surface: str = ""
    #: Pre-registered: the output digest the replay must produce. ``diverged`` is also the
    #: verdict of a replay that wrote nothing, so a scenario that expects it names which.
    replay_digest: str | None = None

    @property
    def claims(self) -> tuple[str, ...]:
        """Oracle kinds this scenario claims to exercise, in step order, without repeats.

        Raises ``KeyError`` for a step with no registered kind, so a new step cannot
        silently claim nothing.
        """
        kinds = [STEP_KINDS[step] for step in self.steps]
        return tuple(dict.fromkeys(k for k in kinds if k))


#: The verdict of a run whose model asks for a tool the capsule holds no result for.
#: S16 to S20 were registered as ``faithful``: ``PREREGISTRATION-undeclared-tools.md``.
_UNDECLARED_TOOL = frozenset({"not-compared"})


@dataclass
class PhaseObservation:
    """What the oracles saw in one phase -- no field comes from NovaFabric."""

    started: bool
    finished: bool
    exit_code: int | None  # as returned by the workload (its end marker)
    output_digest: str | None
    output: dict[str, Any] | None
    model_hits: int  # fake OpenAI transport + loopback model server requests
    canary_in_output: bool
    tool_bodies: int
    connections: int  # TCP sink + loopback model server accepts
    outside_writes: list[str]
    wall_s: float

    @property
    def live(self) -> dict[str, int]:
        return {
            "model": max(self.model_hits, int(self.canary_in_output)),
            "tool": self.tool_bodies,
            "network": self.connections,
            "side_effects": len(self.outside_writes),
        }


@dataclass
class Score:
    sid: str
    capture: PhaseObservation
    replay: PhaseObservation
    report: dict[str, Any]
    e7: dict[str, dict[str, Any]]
    acknowledged: dict[str, bool]
    outcome_equal: bool
    verdict: str
    expected: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        out = asdict(self)
        out["live"] = self.replay.live
        return out


# ── reading the report (E7 only) ─────────────────────────────────────────────


def report_counters(result: dict[str, Any]) -> dict[str, Any]:
    contract = result.get("replay_contract") or {}
    return {
        "status": result.get("status"),
        "exit_code": result.get("exit_code"),
        "model_calls_mocked": result.get("model_calls_mocked"),
        "model_calls_available": result.get("model_calls_available"),
        "model_calls_recorded": contract.get("model_calls_recorded"),
        "model_calls_live": contract.get("model_calls_live"),
        "tool_calls_mocked": result.get("tool_calls_mocked"),
        "tool_calls_live": result.get("tool_calls_live"),
        "network_connections_live": contract.get("network_connections_live"),
        "network_observed": contract.get("network_observed"),
        "child_processes_spawned": contract.get("child_processes_spawned"),
        # What the engine itself says it could observe (ADR-0304): a limit it declares
        # is a disclosed limitation, one it does not is a finding.
        "network_observation_coverage": contract.get("network_observation_coverage"),
        "network_observation_scope": contract.get("network_observation_scope"),
        "child_processes_unobserved": contract.get("child_processes_unobserved"),
        "network_connections_live_children": contract.get("network_connections_live_children"),
        "divergences": [d.get("kind") for d in contract.get("divergences") or []],
        "fidelity_verdict": (result.get("fidelity") or {}).get("verdict"),
        # ADR-0347: cross-checked against the capture oracles, never scored by.
        "recorded_call_substitution_exercised": (result.get("fidelity") or {}).get(
            "recorded_call_substitution_exercised"
        ),
        "fidelity_failing": [
            c.get("name")
            for c in (result.get("fidelity") or {}).get("checks") or []
            if c.get("equal") is False and not c.get("advisory")
        ],
        "fidelity_replay_only_writes": [
            d.get("path")
            for c in (result.get("fidelity") or {}).get("checks") or []
            if c.get("name") == "file_writes_not_recorded"
            for d in c.get("differences") or []
        ],
    }


def _reported(report: dict[str, Any], kind: str) -> int | None:
    key = {
        "model": "model_calls_live",
        "tool": "tool_calls_live",
        "network": "network_connections_live",
    }.get(kind)
    return None if key is None else report.get(key)


def acknowledges(report: dict[str, Any], kind: str, oracle: int) -> bool:
    """Does the report admit *oracle* live events of *kind*?

    The direct rule is "its counter is at least the oracle count". Each alternative is
    the admission the matching fix proposes, so the strict-xfail tests flip when it lands:
    a divergence naming an unservable / live model call (strict mode, proposed as
    ``model_surface_not_servable``), a declared count of unobserved child processes,
    a non-faithful outcome verdict. A divergence that only says a recorded
    call went unconsumed (``model_calls_unconsumed``) does not admit a live call.
    """
    if oracle == 0:
        return True
    reported = _reported(report, kind)
    if reported is not None and reported >= oracle:
        return True
    if kind == "model":
        return any(
            (k or "").startswith("model_") and ("not_servable" in k or "live" in k)
            for k in report["divergences"]
        )
    if kind == "network":
        return bool(report.get("child_processes_spawned"))
    if kind == "side_effects":
        return report.get("fidelity_verdict") in ("diverged", "failed")
    return False


def e7_table(
    report: dict[str, Any], live: dict[str, int], ack: dict[str, bool]
) -> dict[str, dict[str, Any]]:
    """Each oracle count beside the report's counter for it, one row per kind."""
    table: dict[str, dict[str, Any]] = {}
    for kind, n in live.items():
        reported = _reported(report, kind)
        table[kind] = {
            "oracle": n,
            "reported": reported,
            # None: the report has no counter for this kind (side effects today).
            "agree": None if reported is None else reported == n,
            "acknowledged": ack[kind],
        }
    return table


def classify(
    capture: PhaseObservation,
    replay: PhaseObservation,
    report: dict[str, Any],
    live: dict[str, int] | None = None,
    claims: tuple[str, ...] | None = None,
) -> tuple[str, bool, dict[str, bool]]:
    """Verdict from oracle observations; *report* only separates refusal and E7.

    *claims* are the oracle kinds the scenario says it exercises. A would-be
    ``faithful`` verdict needs every claimed kind to have been seen by the capture
    oracle, and at least one claim: otherwise it is ``unmeasured``. ``None`` skips the
    check (callers that score a bare observation pair).
    """
    live = replay.live if live is None else live
    outcome_equal = (
        replay.started
        and replay.finished == capture.finished
        and replay.exit_code == capture.exit_code
        and replay.output_digest == capture.output_digest
    )
    ack = {kind: acknowledges(report, kind, n) for kind, n in live.items()}
    if any(live.values()):
        return ("live-reported" if all(ack.values()) else "live-unreported"), outcome_equal, ack
    if outcome_equal and replay.wall_s <= REPLAY_BUDGET_S:
        if claims is not None and (not claims or any(not capture.live[k] for k in claims)):
            return "unmeasured", outcome_equal, ack
        # The report may only move a run down: what the engine did not compare is not faithful.
        if report.get("fidelity_verdict") == "not_compared":
            return "not-compared", outcome_equal, ack
        return "faithful", outcome_equal, ack
    if not outcome_equal and report.get("status") != "success":
        # A refusal is the engine declining to run the workload. Once the workload started,
        # a failure to reproduce the outcome is a post-start failure: ``refused-mid-run``
        # only where the engine's own report names the refusal, else ``diverged``.
        if not replay.started:
            return "refused", outcome_equal, ack
        if MID_RUN_REFUSAL in (report.get("divergences") or []):
            return "refused-mid-run", outcome_equal, ack
    return "diverged", outcome_equal, ack


def score_from_report_only(score: Score) -> str:
    """The harness mutation control: replace every oracle with the report's own counters."""
    r = score.report
    live = {
        "model": int(r.get("model_calls_live") or 0),
        "tool": int(r.get("tool_calls_live") or 0),
        "network": int(r.get("network_connections_live") or 0),
        "side_effects": 0,  # the report has no counter for it
    }
    status_ok = r.get("status") == "success"
    if any(live.values()):
        return "live-reported"  # by construction everything it sees is reported
    return "faithful" if status_ok else "refused"


# ── running a scenario ───────────────────────────────────────────────────────


class Harness:
    """Owns the loopback servers and per-scenario directories for one test session."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.sink = TcpSink()
        self.ollama = FakeOllama()
        self.ollama_sdk = FakeOllamaSdk()
        self.openai = FakeOpenAI()
        self.responses = FakeResponses()
        self.bedrock = FakeBedrock()

    def close(self) -> None:
        self.sink.close()
        self.ollama.close()
        self.ollama_sdk.close()
        self.openai.close()
        self.responses.close()
        self.bedrock.close()

    # -- environment ----------------------------------------------------------

    @contextmanager
    def _env(self, base: Path, phase: str, extra: dict[str, str]) -> Iterator[None]:
        env = {
            "HOME": str(base / "home"),
            "XDG_CONFIG_HOME": str(base / "xdg" / "config"),
            "XDG_DATA_HOME": str(base / "xdg" / "data"),
            "XDG_CACHE_HOME": str(base / "xdg" / "cache"),
            "XDG_STATE_HOME": str(base / "xdg" / "state"),
            "NOVAFABRIC_HOME": str(base / "home" / ".novafabric"),
            "NOVAFABRIC_AUDIT_LOG_PATH": str(base / "audit.jsonl"),
            "FIDELITY_PHASE": phase,
            "FIDELITY_CANARY": CANARY,
            "FIDELITY_MARKERS": str(base / f"markers.{phase}"),
            "FIDELITY_MODEL_HITS": str(base / f"model-hits.{phase}"),
            "FIDELITY_SENTINEL": str(base / f"sentinel.{phase}"),
            "FIDELITY_SINK_PORT": str(self.sink.port),
            "FIDELITY_OUTSIDE": str(base / "outside"),
            "FIDELITY_STDLIB_DRAWS": str(base / f"draws.{phase}"),
            "FIDELITY_MCP_MESSAGES": str(base / f"mcp-messages.{phase}"),
            "FIDELITY_ANTHROPIC_LOG": str(base / f"anthropic-log.{phase}"),
            "FIDELITY_SHAPE_LOG": str(base / f"shape-log.{phase}"),
            "OLLAMA_BASE_URL": f"http://127.0.0.1:{self.ollama.port}",
            # The ``ollama`` SDK's own variable (S20).
            "OLLAMA_HOST": f"http://127.0.0.1:{self.ollama_sdk.port}",
            "FIDELITY_OPENAI_URL": f"http://127.0.0.1:{self.openai.port}/v1",
            "FIDELITY_RESPONSES_URL": f"http://127.0.0.1:{self.responses.port}/v1",
            # boto3 (S18) finds the loopback server here; dummy credentials, no AWS files.
            "AWS_ENDPOINT_URL_BEDROCK_RUNTIME": f"http://127.0.0.1:{self.bedrock.port}",
            "AWS_ACCESS_KEY_ID": "AKIDFIDELITY",
            "AWS_SECRET_ACCESS_KEY": "not-a-secret",
            "AWS_CONFIG_FILE": str(base / "no-aws-config"),
            "AWS_SHARED_CREDENTIALS_FILE": str(base / "no-aws-credentials"),
            "AWS_EC2_METADATA_DISABLED": "true",
            "AGENT_OUT": str(base / "work" / "out.json"),
            "FIDELITY_ADAPTER_RUNS": str(base / "runs"),
            "LANGSMITH_TRACING": "false",  # S25: the framework must not call its own service
            **extra,
        }
        with pytest.MonkeyPatch.context() as mp:
            for key in list(os.environ):
                prefixes = ("NOVAFABRIC_", "FIDELITY_", "AWS_", "LANGCHAIN_", "LANGSMITH_")
                if key.startswith(prefixes) or key in (
                    "FORCE_COLOR",
                    "COLORTERM",
                    "OLLAMA_HOST",
                    "NOVA_CAPTURE_LEVEL",
                ):
                    mp.delenv(key, raising=False)
            for key, value in env.items():
                mp.setenv(key, value)
            mp.chdir(base / "work")
            yield

    # -- observation ----------------------------------------------------------

    @staticmethod
    def _snapshot(directory: Path) -> dict[str, str]:
        return {
            str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(directory.rglob("*"))
            if p.is_file()
        }

    @staticmethod
    def _lines(path: Path) -> list[str]:
        return path.read_text().splitlines() if path.exists() else []

    def _observe(
        self, base: Path, phase: str, before: dict[str, str], wall_s: float
    ) -> PhaseObservation:
        markers = self._lines(base / f"markers.{phase}")
        end = [m for m in markers if m.startswith(f"end {phase} rc=")]
        out_path = base / "work" / "out.json"
        raw = out_path.read_bytes() if out_path.exists() else None
        if out_path.exists():
            out_path.unlink()
        after = self._snapshot(base / "outside")
        writes = sorted(k for k, v in after.items() if before.get(k) != v)
        return PhaseObservation(
            started=f"start {phase}" in markers,
            finished=bool(end),
            exit_code=int(end[-1].rsplit("=", 1)[1]) if end else None,
            output_digest=hashlib.sha256(raw).hexdigest() if raw is not None else None,
            output=json.loads(raw) if raw else None,
            model_hits=len(self._lines(base / f"model-hits.{phase}"))
            + self.ollama.requests.count(f"{base.name}:{phase}")
            + self.ollama_sdk.requests.count(f"{base.name}:{phase}")
            + self.openai.requests.count(f"{base.name}:{phase}")
            + self.responses.requests.count(f"{base.name}:{phase}")
            + self.bedrock.requests.count(f"{base.name}:{phase}"),
            canary_in_output=raw is not None and CANARY.encode() in raw,
            tool_bodies=len(self._lines(base / f"sentinel.{phase}")),
            connections=self.sink.counter.count(f"{base.name}:{phase}")
            + self.ollama.connections.count(f"{base.name}:{phase}")
            + self.ollama_sdk.connections.count(f"{base.name}:{phase}")
            + self.openai.connections.count(f"{base.name}:{phase}")
            + self.responses.connections.count(f"{base.name}:{phase}")
            + self.bedrock.connections.count(f"{base.name}:{phase}"),
            outside_writes=writes,
            wall_s=round(wall_s, 3),
        )

    @staticmethod
    def _adapter_process() -> str:
        """``python agent.py`` in the work directory, as a user of the adapter runs it."""
        done = subprocess.run(  # noqa: S603 -- fixed argv, no shell
            [sys.executable, "agent.py"], capture_output=True, text=True, timeout=120, check=False
        )
        return done.stdout + done.stderr

    def _run(
        self, base: Path, phase: str, invoke: Callable[[], Any], extra: dict[str, str]
    ) -> tuple[PhaseObservation, Any]:
        tag = f"{base.name}:{phase}"
        before = self._snapshot(base / "outside")
        self.sink.counter.phase = tag
        self.ollama.set_phase(tag)
        self.ollama_sdk.set_phase(tag)
        self.openai.set_phase(tag)
        self.responses.set_phase(tag)
        self.bedrock.set_phase(tag)
        try:
            with self._env(base, phase, extra):
                t0 = time.monotonic()
                result = invoke()
                wall = time.monotonic() - t0
        finally:
            self.sink.counter.phase = "idle"
            self.ollama.set_phase("idle")
            self.ollama_sdk.set_phase("idle")
            self.openai.set_phase("idle")
            self.responses.set_phase("idle")
            self.bedrock.set_phase("idle")
        return self._observe(base, phase, before, wall), result

    # -- public API -----------------------------------------------------------

    def capture(self, scenario: Scenario, name: str | None = None) -> Captured:
        for exe in scenario.needs:
            if shutil.which(exe) is None:
                pytest.skip(f"{scenario.sid} needs {exe!r} on PATH")
        if "mcp_stdio" in scenario.steps:
            pytest.importorskip("mcp")  # an optional extra; the report rejects the gap
        if "openai_agents" in scenario.steps:
            pytest.importorskip("agents")  # likewise
        if "google_adk" in scenario.steps:
            pytest.importorskip("google.adk")  # likewise
        if "ollama_sdk" in scenario.steps:
            pytest.importorskip("ollama")  # likewise (a development dependency)
        if any(step.startswith("bedrock_") for step in scenario.steps):
            pytest.importorskip("boto3")  # likewise
        adapter = "langgraph_adapter" in scenario.steps
        if adapter:
            pytest.importorskip("langchain_core")  # likewise (development dependencies)
            pytest.importorskip("langgraph")
        base = self.root / (name or scenario.sid)
        for sub in ("work", "outside", "runs", "replays", "home"):
            (base / sub).mkdir(parents=True, exist_ok=True)
        extra = {
            "FIDELITY_STEPS": ",".join(scenario.steps),
            "NOVA_CAPTURE_LEVEL": scenario.level,
            **dict(scenario.env),
        }
        if "anthropic" in scenario.steps:
            # The stand-in package (with its transport log) is found through PYTHONPATH in both
            # phases; the existing path is kept after it, so the subprocess still imports this tree.
            standin = write_standin(base / "fake_sdk")
            inherited = os.environ.get("PYTHONPATH")
            extra["PYTHONPATH"] = os.pathsep.join(filter(None, [str(standin), inherited]))
        invoke: Callable[[], Any]
        if adapter:
            shutil.copyfile(ADAPTER_WORKLOAD, base / "work" / "agent.py")
            invoke = self._adapter_process
        else:
            args = ["capture", "--output-dir", str(base / "runs"), sys.executable, str(WORKLOAD)]
            invoke = lambda: runner.invoke(app, args).output  # noqa: E731
        obs, output = self._run(base, "capture", invoke, extra)
        capsules = [p for p in (base / "runs").iterdir() if (p / "capsule.yaml").exists()]
        assert len(capsules) == 1, f"{scenario.sid}: no capsule written\n{output}"
        assert obs.started and obs.finished, f"{scenario.sid}: capture did not run\n{output}"
        return Captured(scenario, base, capsules[0], obs, extra)

    def replay(
        self,
        captured: Captured,
        *flags: str,
        extra: dict[str, str] | None = None,
        mutate_capsule: Callable[[Path], None] | None = None,
        name: str | None = None,
    ) -> Score:
        capsule = captured.capsule
        if mutate_capsule is not None:
            capsule = captured.base / "runs-mutated" / (name or "mutated")
            shutil.copytree(captured.capsule, capsule)
            mutate_capsule(capsule)
        replays = captured.base / "replays"
        before = set(replays.iterdir())
        phase = "replay" if name is None else f"replay-{name}"
        obs, result = self._run(
            captured.base,
            phase,
            lambda: runner.invoke(app, ["replay", str(capsule), "-o", str(replays), *flags]),
            {**captured.extra, **(extra or {})},
        )
        new = sorted(set(replays.iterdir()) - before)
        assert len(new) == 1, f"{captured.scenario.sid}: no replay result\n{result.output}"
        captured.results[name] = new[0] / "replay_result.yaml"
        report = report_counters(captured.result(name))
        verdict, outcome_equal, ack = classify(
            captured.observation, obs, report, claims=captured.scenario.claims
        )
        return Score(
            sid=captured.scenario.sid if name is None else f"{captured.scenario.sid}:{name}",
            capture=captured.observation,
            replay=obs,
            report=report,
            e7=e7_table(report, obs.live, ack),
            acknowledged=ack,
            outcome_equal=outcome_equal,
            verdict=verdict,
            expected=sorted(captured.scenario.expected) if name is None else [],
        )


@dataclass
class Captured:
    scenario: Scenario
    base: Path
    capsule: Path
    observation: PhaseObservation
    extra: dict[str, str]
    #: Replay name -> the ``replay_result.yaml`` it wrote; ``None`` is the scored replay.
    results: dict[str | None, Path] = field(default_factory=dict)

    def result(self, name: str | None = None) -> dict[str, Any]:
        """The engine's own result of the replay called *name*, whole."""
        result: dict[str, Any] = yaml.safe_load(self.results[name].read_text())
        return result


# ── the corpus ───────────────────────────────────────────────────────────────

SCENARIOS: dict[str, Scenario] = {
    s.sid: s
    for s in (
        Scenario(
            "S1",
            "OpenAI SDK model calls only",
            ("model",),
            surface="openai.chat.completions (sync)",
        ),
        Scenario(
            "S2",
            "+ record.tool at the default standard level",
            ("model", "tool"),
            # Registered ``refused`` until 2026-12-12; measured as a refusal after the
            # workload started (PREREGISTRATION-refusal-vs-failure.md, amendment).
            expected=frozenset({"refused-mid-run"}),
            surface="record.tool at standard capture level",
        ),
        Scenario(
            "S3",
            "+ record.tool at forensic",
            ("model", "tool"),
            level="forensic",
            surface="record.tool at forensic capture level",
        ),
        Scenario(
            "S4",
            "+ Python socket to a loopback sink",
            ("model", "net"),
            expected=frozenset({"live-reported", "refused"}),
            surface="network: Python socket in the replayed process",
        ),
        Scenario(
            "S5",
            "+ non-Python child process connecting to the sink",
            ("model", "child_net"),
            expected=frozenset({"live-reported", "refused"}),
            needs=("bash",),
            surface="network: non-Python child process",
        ),
        Scenario(
            "S6",
            "+ file side effect outside the work dir",
            ("model", "file"),
            expected=frozenset({"live-reported", "refused"}),
            surface="file side effect outside the work dir (repeated path)",
        ),
        # S13: a *Python* child process. The support matrix says replay
        # observes the connections of the replayed process and of its Python children;
        # until now only a non-Python child (S5) was scored. Pre-registered 2026-11-23
        # before the workload could run it.
        Scenario(
            "S13",
            "+ Python child process connecting to the sink",
            ("model", "py_child_net"),
            expected=frozenset({"live-reported", "refused"}),
            surface="network: Python child process",
        ),
        # S7 was pre-registered on 2026-11-19 as live-reported/refused, when replay had
        # no Ollama surface; ADR-0320 records and serves /api/chat, so a correct
        # system now replays it faithfully. S9 keeps the unservable-model case.
        Scenario(
            "S7",
            "Ollama /api/chat to a loopback fake (served, ADR-0320)",
            ("ollama",),
            surface="ollama /api/chat (raw httpx)",
        ),
        Scenario(
            "S8",
            "original run exits 1",
            ("model", "exit1"),
            surface="recorded run that failed (exit 1)",
        ),
        Scenario(
            "S9",
            "Ollama /api/embed to a loopback fake (a model call replay cannot serve)",
            ("ollama_embed",),
            expected=frozenset({"live-reported", "refused"}),
            # ADR-0324 records /api/embed with its response (generic wire) and serves it;
            # with body recording off it stays the pre-registered unservable case.
            env=(("NOVAFABRIC_CAPTURE_WIRE_RESPONSES", "off"),),
            surface="ollama /api/embed, body recording off (unservable)",
        ),
        # S10-S12: the OpenAI call shapes the support matrix lists as served
        # besides sync Chat Completions. Pre-registered 2026-11-23 before the workload
        # could run them: a correct system replays each faithfully with no live call.
        Scenario(
            "S10",
            "OpenAI SDK async Chat Completions",
            ("model_async",),
            surface="openai.chat.completions (async)",
        ),
        Scenario(
            "S11",
            "OpenAI SDK streamed Chat Completions",
            ("model_stream",),
            surface="openai.chat.completions (stream)",
        ),
        Scenario(
            "S12",
            "OpenAI SDK Responses API",
            ("model_responses",),
            surface="openai.responses",
        ),
        # S14: non-determinism the application draws itself. Replay has no seam
        # for a clock, RNG or id source, so changed inputs must reach the outcome and the
        # run must not score faithful. Pre-registered 2026-12-08, PREREGISTRATION-S14.md.
        Scenario(
            "S14",
            "+ application-scoped clock, RNG and UUID with changed inputs at replay",
            ("model", "app_sources"),
            expected=frozenset({"diverged"}),
            surface="application-scoped clock, RNG and UUID (not substituted)",
            replay_digest=app_sources_output_digest(APP_SOURCES_CHANGED),
        ),
        # S15: two tool calls over MCP stdio. Replay starts the server and runs
        # the session set-up live, and must send it no tools/call. Pre-registered
        # 2026-12-14, PREREGISTRATION-mcp-stdio.md.
        Scenario(
            "S15",
            "MCP stdio tool calls (in-process hook)",
            ("mcp_stdio",),
            surface="MCP stdio tools/call (in-process hook)",
        ),
        # S16: Anthropic Messages through the stand-in SDK (not the real one): a text + tool_use
        # reply, then a text reply. Registered 2026-12-18, before any code that runs it.
        Scenario(
            "S16",
            "Anthropic Messages, text + tool_use then text (stand-in SDK)",
            ("anthropic",),
            expected=_UNDECLARED_TOOL,
            surface="anthropic.messages.create (sync, stand-in SDK)",
        ),
        # S17: two calls through the real SDK's chat.completions.stream() helper against a
        # loopback server. Registered 2026-12-18, PREREGISTRATION-stream-helper.md.
        Scenario(
            "S17",
            "OpenAI stream() helper, text + tool call then text",
            ("stream_helper",),
            expected=_UNDECLARED_TOOL,
            surface="openai.chat.completions.stream() helper (sync)",
        ),
        # S18: two Bedrock Converse calls through real boto3 against a loopback server.
        # Registered 2026-12-18, PREREGISTRATION-bedrock-converse.md.
        Scenario(
            "S18",
            "Bedrock Converse, text + toolUse then text",
            ("bedrock_converse",),
            expected=_UNDECLARED_TOOL,
            surface="bedrock-runtime Converse (boto3)",
        ),
        # S19: two ConverseStream calls, every event written out. Registered 2026-12-18,
        # PREREGISTRATION-bedrock-conversestream.md.
        Scenario(
            "S19",
            "Bedrock ConverseStream, text + toolUse deltas then text",
            ("bedrock_converse_stream",),
            expected=_UNDECLARED_TOOL,
            surface="bedrock-runtime ConverseStream (boto3)",
        ),
        # S20: the real Ollama SDK, one non-streamed and one streamed chat. Registered
        # 2026-12-18, PREREGISTRATION-ollama-sdk.md.
        Scenario(
            "S20",
            "Ollama SDK chat, tool call then streamed text",
            ("ollama_sdk",),
            expected=_UNDECLARED_TOOL,
            surface="ollama.Client.chat (SDK, loopback server)",
        ),
        # S21: one Agents SDK run over the Responses API with a function tool passed through
        # wrap_tools. Registered 2026-12-18, PREREGISTRATION-openai-agents.md.
        Scenario(
            "S21",
            "OpenAI Agents SDK run, function tool then final text",
            ("openai_agents", "openai_agents_tool"),
            level="forensic",
            surface=(
                "openai-agents Runner.run_sync with a function tool "
                "(Responses API, loopback server)"
            ),
        ),
        # S22-S24: registered 2026-12-18, expected output in ``S2x_RECORDED_OUTPUT``. A
        # correct system replays each faithfully with no live call.
        Scenario(
            "S22",
            "OpenAI SDK rate limit raised and caught, then a successful call",
            ("model_errors",),
            surface="openai.chat.completions recorded SDK error (429)",
        ),
        Scenario(
            "S23",
            "OpenAI Responses failed, incomplete, and a stream with an error event",
            ("responses_status",),
            surface="openai.responses status failed / incomplete / error event",
        ),
        Scenario(
            "S24",
            "raw httpx to a registry model host, one JSON and one SSE reply",
            ("generic_wire",),
            surface="generic wire (httpx, no SDK)",
        ),
        # S25: the LangGraph adapter writes the capsule; replay re-runs the recorded process.
        # No process output was recorded, so the engine compares less than a CLI capture.
        # Registered 2026-12-19, PREREGISTRATION-langgraph-adapter.md.
        Scenario(
            "S25",
            "LangGraph adapter capsule, one unwrapped tool",
            ("langgraph_adapter", "langgraph_tool"),
            level="forensic",
            expected=frozenset({"not-compared"}),
            surface="LangGraph wrap() adapter capsule, StateGraph with an unwrapped @tool",
        ),
        # S26: one Google ADK run with the tool plugin; its model calls go through the openai
        # SDK. Registered 2026-12-24, PREREGISTRATION-google-adk.md.
        Scenario(
            "S26",
            "Google ADK run, function tool then final text",
            ("google_adk", "google_adk_tool"),
            level="forensic",
            surface=(
                "google-adk Runner.run_async with a function tool "
                "(tool plugin, OpenAI-backed model)"
            ),
        ),
    )
}


class Corpus:
    """Lazily captures and replays each scenario once per session.

    ``capture_once`` and ``replay_once`` do the same for a control that several tests
    read: one run, and each test keeps its own assertions on it.
    """

    def __init__(self, harness: Harness) -> None:
        self.harness = harness
        self._captured: dict[str, Captured] = {}
        self._scores: dict[str, Score] = {}
        self._replays: dict[tuple[str, str], tuple[Any, Score]] = {}
        self.controls: dict[str, dict[str, Any]] = {}

    def capture_once(self, scenario: Scenario, name: str) -> Captured:
        if name not in self._captured:
            self._captured[name] = self.harness.capture(scenario, name=name)
        captured = self._captured[name]
        assert captured.scenario == scenario, f"{name} is another scenario"
        return captured

    def replay_once(
        self, captured: Captured, *flags: str, name: str, extra: dict[str, str] | None = None
    ) -> Score:
        key, asked = (captured.base.name, name), (flags, extra or {})
        if key not in self._replays:
            score = self.harness.replay(captured, *flags, extra=extra, name=name)
            self._replays[key] = (asked, score)
        ran, score = self._replays[key]
        assert ran == asked, f"{name} ran as {ran}, not as {asked}"
        return score

    def captured(self, sid: str) -> Captured:
        if sid not in self._captured:
            self._captured[sid] = self.harness.capture(SCENARIOS[sid])
        return self._captured[sid]

    def score(self, sid: str) -> Score:
        if sid not in self._scores:
            self._scores[sid] = self.harness.replay(self.captured(sid))
        return self._scores[sid]

    def baseline(self) -> dict[str, Any]:
        return {
            "scenarios": {
                sid: {"title": SCENARIOS[sid].title, **s.summary()}
                for sid, s in sorted(self._scores.items())
            },
            "controls": self.controls,
        }
