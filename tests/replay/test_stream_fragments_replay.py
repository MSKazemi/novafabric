"""A mocked replay never reads faithful when a streamed call is served differently.

Capture records where each stream's content and tool-call argument strings were cut and how
the argument strings were written -- lengths and a style name, no content. Replay serves the
same pieces, and the ``stream_bytes`` check says whether it could: ``differs`` fails the
verdict, ``unrecorded`` (a capsule captured before this) leaves it ``not_compared``.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml

from novafabric.capture.hooks import _stream_fragments
from novafabric.capture.hooks._sdk_streams import (
    AnthropicStreamAccumulator,
    attach_stream_fragments,
)
from novafabric.capture.hooks._stream_fragments import (
    StreamFragments,
    argument_style,
    arguments_text,
)
from novafabric.capture.hooks._tool_call_refs import parse_tool_arguments
from novafabric.cli.main import app
from novafabric.replay._dispatcher import _anthropic_events, _responses_events
from novafabric.replay._fidelity import stream_bytes_check
from novafabric.replay._stream_bytes import StreamPlan
from replay.fidelity._cli_runner import runner

pytest.importorskip("openai")

REPO = Path(__file__).resolve().parents[2]
_RESULT_SCHEMA = json.loads((REPO / "schemas" / "replay-result.schema.json").read_text())
_CALL_SCHEMA = json.loads(
    (REPO / "src" / "novafabric" / "schemas" / "model-call.schema.json").read_text()
)
EXT = "io.novafabric.stream_fragments"

TEXT = ["Look", "ing it", " up."]

AGENT = """
import json, os
import openai

client = openai.OpenAI(
    api_key="sk-test-not-a-key", base_url=os.environ["AGENT_URL"], max_retries=0
)
kind = os.environ["AGENT_KIND"]
messages = [{"role": "user", "content": "q"}]
seen = {"text": [], "arguments": []}
# The arguments are this agent's output and it runs no function, so it forces the one tool.
# Unforced, replay could not tell that from a tool that ran live (``undeclared_tool_calls``).
schema = {"type": "object", "additionalProperties": False, "required": ["city", "days"],
          "properties": {"city": {"type": "string"}, "days": {"type": "integer"}}}
function = {"name": "get_weather", "parameters": schema, "strict": True}
forced = {"tools": [{"type": "function", "function": function}],
          "tool_choice": {"type": "function", "function": {"name": "get_weather"}}}
if kind == "helper":
    with client.chat.completions.stream(model="m", messages=messages, **forced) as stream:
        for event in stream:
            if event.type == "content.delta":
                seen["text"].append(event.delta)
        refs = stream.get_final_completion().choices[0].message.tool_calls or []
    seen["arguments"] = [r.function.arguments for r in refs]
elif kind == "chat":
    for chunk in client.chat.completions.create(
        model="m", messages=messages, stream=True, **forced
    ):
        for choice in chunk.choices:
            if choice.delta.content:
                seen["text"].append(choice.delta.content)
            for call in choice.delta.tool_calls or []:
                if call.function.arguments:
                    seen["arguments"].append(call.function.arguments)
else:
    for event in client.responses.create(
        model="m", input="q", stream=True, tools=[{"type": "function", **function}],
        tool_choice={"type": "function", "name": "get_weather"},
    ):
        if event.type == "response.output_text.delta":
            seen["text"].append(event.delta)
        elif event.type == "response.function_call_arguments.delta":
            seen["arguments"].append(event.delta)
# The outcome holds what a consumer folds the stream into, arguments parsed. How it
# arrived goes to a side log, only where a test asks for one: without it the verdict
# on the bytes rests on ``stream_bytes`` alone.
with open(os.environ["AGENT_OUT"], "w") as handle:
    json.dump({"text": "".join(seen["text"]),
               "arguments": json.loads("".join(seen["arguments"]))}, handle)
if os.environ.get("AGENT_SIDE"):
    with open(os.environ["AGENT_SIDE"], "w") as handle:
        json.dump(seen, handle)
"""


def _chat_events(arguments: list[str]) -> list[dict[str, Any]]:
    deltas: list[dict[str, Any]] = [{"role": "assistant", "content": ""}]
    deltas += [{"content": piece} for piece in TEXT]
    deltas.append({"tool_calls": [{
        "index": 0, "id": "call_1", "type": "function",
        "function": {"name": "get_weather", "arguments": ""},
    }]})
    deltas += [{"tool_calls": [{"index": 0, "function": {"arguments": a}}]} for a in arguments]
    base = {"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": "m"}
    events = [
        {**base, "choices": [{"index": 0, "delta": d, "finish_reason": None}]} for d in deltas
    ]
    events.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
    return events


def _sse_responses(arguments: list[str]) -> list[dict[str, Any]]:
    text, args = "".join(TEXT), "".join(arguments)
    message = {
        "type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }
    call = {
        "type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "get_weather",
        "arguments": args, "status": "completed",
    }
    response = {
        "id": "resp_1", "object": "response", "created_at": 0, "model": "m",
        "status": "completed", "output": [message, call], "parallel_tool_calls": True,
        "tool_choice": "auto", "tools": [],
    }
    events: list[dict[str, Any]] = [
        {"type": "response.created", "response": {**response, "output": []}},
        {"type": "response.output_item.added", "output_index": 0,
         "item": {**message, "content": []}},
        {"type": "response.content_part.added", "item_id": "msg_1", "output_index": 0,
         "content_index": 0, "part": {"type": "output_text", "text": "", "annotations": []}},
    ]
    events += [
        {"type": "response.output_text.delta", "item_id": "msg_1", "output_index": 0,
         "content_index": 0, "delta": piece, "logprobs": []}
        for piece in TEXT
    ]
    events += [
        {"type": "response.output_text.done", "item_id": "msg_1", "output_index": 0,
         "content_index": 0, "text": text, "logprobs": []},
        {"type": "response.content_part.done", "item_id": "msg_1", "output_index": 0,
         "content_index": 0, "part": {"type": "output_text", "text": text, "annotations": []}},
    ]
    events.append({"type": "response.output_item.done", "output_index": 0, "item": message})
    events.append({"type": "response.output_item.added", "output_index": 1,
                   "item": {**call, "arguments": ""}})
    events += [
        {"type": "response.function_call_arguments.delta", "item_id": "fc_1",
         "output_index": 1, "delta": piece}
        for piece in arguments
    ]
    events.append({"type": "response.function_call_arguments.done", "item_id": "fc_1",
                   "output_index": 1, "name": "get_weather", "arguments": args})
    events.append({"type": "response.output_item.done", "output_index": 1, "item": call})
    events.append({"type": "response.completed", "response": response})
    return [{**e, "sequence_number": i} for i, e in enumerate(events)]


class _Server:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.hits = 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 -- http.server API
                self.rfile.read(int(self.headers.get("content-length", 0)))
                owner.hits += 1
                body = "".join(
                    (f"event: {e['type']}\n" if "type" in e else "") + f"data: {json.dumps(e)}\n\n"
                    for e in owner.events
                )
                if self.path.endswith("/chat/completions"):
                    body += "data: [DONE]\n\n"
                raw = body.encode()
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args: Any) -> None:
                pass

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}/v1"
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


@pytest.fixture
def server() -> Iterator[_Server]:
    srv = _Server()
    yield srv
    srv.close()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _Server) -> dict[str, Path]:
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT)
    paths = {
        "agent": agent, "out": tmp_path / "out.json",
        "runs": tmp_path / "runs", "replays": tmp_path / "replays",
        "side": tmp_path / "side.log",
    }
    monkeypatch.delenv("AGENT_SIDE", raising=False)
    monkeypatch.setenv("AGENT_OUT", str(paths["out"]))
    monkeypatch.setenv("AGENT_URL", server.url)
    for var in ("FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(var, raising=False)
    return paths


def _capture(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, kind: str) -> Path:
    monkeypatch.setenv("AGENT_KIND", kind)
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    return capsule


def _seen(env: dict[str, Path]) -> dict[str, Any]:
    seen: dict[str, Any] = json.loads(env["side"].read_text())
    return seen


def _replay(env: dict[str, Path], capsule: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    runner.invoke(app, ["replay", str(capsule), "-o", str(env["replays"])])
    return _result(env)


def _result(env: dict[str, Path]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The ``fidelity`` block and ``stream_bytes`` check of the one replay in *env*."""
    (replay_dir,) = list(env["replays"].iterdir())
    result = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    jsonschema.validate(result, _RESULT_SCHEMA)
    checks = {c["name"]: c for c in result["fidelity"]["checks"]}
    return result["fidelity"], checks["stream_bytes"]


def _records(capsule: Path) -> list[dict[str, Any]]:
    lines = (capsule / "model-calls.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _events(kind: str, arguments: list[str]) -> list[dict[str, Any]]:
    return (_sse_responses if kind == "responses" else _chat_events)(arguments)


@pytest.mark.parametrize("kind", ["chat", "helper", "responses"])
@pytest.mark.parametrize(
    "arguments",
    [['{"days":2,', '"city":"Zürich"}'], ['{"days": 2, ', '"city": "Paris"}']],
    ids=["compact-utf8", "spaced"],
)
def test_the_recorded_pieces_and_argument_bytes_are_served(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server,
    kind: str, arguments: list[str],
) -> None:
    server.events = _events(kind, arguments)
    monkeypatch.setenv("AGENT_SIDE", str(env["side"]))
    capsule = _capture(env, monkeypatch, kind)
    captured = _seen(env)
    env["side"].unlink()
    (record,) = [r for r in _records(capsule) if EXT in (r.get("extensions") or {})]
    jsonschema.validate(record, _CALL_SCHEMA)
    assert "Zürich" not in json.dumps(record["extensions"][EXT], ensure_ascii=False)
    if kind == "responses":
        delivered = [event["type"] for event in server.events]
        recorded = [t for t, _, n in record["extensions"][EXT]["events"] for _ in range(n)]
        assert recorded == delivered

    fidelity, check = _replay(env, capsule)

    assert server.hits == 1, "the replay reached the server"
    replayed = _seen(env)
    assert replayed == captured
    # The helper reports the role chunk's empty content as a delta of its own.
    assert captured["text"] == (["", *TEXT] if kind == "helper" else TEXT)
    expected = ["".join(arguments)] if kind == "helper" else arguments
    assert captured["arguments"] == expected
    assert check["equal"] is True, check
    assert fidelity["verdict"] == "faithful", fidelity


@pytest.mark.parametrize("kind", ["chat", "responses"])
def test_an_argument_string_replay_cannot_reproduce_is_not_faithful(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server, kind: str
) -> None:
    server.events = _events(kind, ['{ "city" :\n', '"Paris" }'])
    capsule = _capture(env, monkeypatch, kind)

    fidelity, check = _replay(env, capsule)

    assert check["equal"] is False, check
    assert fidelity["verdict"] == "diverged", fidelity
    assert [c["name"] for c in fidelity["checks"]
            if c["equal"] is False and not c.get("advisory")] == ["stream_bytes"]


def test_a_capsule_without_the_recorded_pieces_is_not_compared(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    server.events = _events("chat", ['{"city":"Paris"}'])
    capsule = _capture(env, monkeypatch, "chat")
    records = _records(capsule)
    for record in records:
        (record.get("extensions") or {}).pop(EXT, None)
    (capsule / "model-calls.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))

    fidelity, check = _replay(env, capsule)

    assert check["equal"] is None, check
    assert fidelity["verdict"] == "not_compared", fidelity


# ── units: what is recorded and how it is served back ────────────────────────


@pytest.mark.parametrize(
    ("raw", "style"),
    [
        ('{"a":1,"b":"x"}', "compact"),
        ('{"a": 1}', "spaced"),
        ('{"a":"é"}', "compact-utf8"),
        ('{"a":"\\u00e9"}', "compact"),
        ("", "empty"),
        ('{"a":', "verbatim"),
        ("[1]", "verbatim"),
        ('{"a" : 1}', None),
        ('{"a":1.50}', None),
        ('{"a":1,"a":2}', None),
    ],
)
def test_an_argument_string_is_named_only_when_it_can_be_rebuilt(
    raw: str, style: str | None
) -> None:
    assert argument_style(raw) == style
    if style is not None:
        assert arguments_text(parse_tool_arguments(raw), style) == raw


def test_two_strings_in_one_chunk_are_recorded_as_regrouped() -> None:
    fragments = StreamFragments()
    fragments.add([(0, None, "a"), (0, 0, "{}")])
    value = fragments.extension([(0, 0, "{}")])
    assert value is not None and value["regrouped"] is True


def test_past_the_fragment_limit_the_record_says_the_cuts_were_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_stream_fragments, "MAX_FRAGMENTS", 2)
    fragments = StreamFragments()
    for _ in range(3):
        fragments.add([(0, None, "a")])
    value = fragments.extension([])
    assert value == {"fragments": [], "argument_styles": [], "truncated": True}


def _anthropic_record(partials: list[str], texts: list[str]) -> dict[str, Any]:
    """The record capture writes for a Messages stream of one text and one tool block."""
    accumulator = AnthropicStreamAccumulator()
    accumulator.add({"type": "message_start", "message": {"id": "m1", "model": "m"}})
    accumulator.add({"type": "content_block_start", "index": 0,
                     "content_block": {"type": "text", "text": ""}})
    for text in texts:
        accumulator.add({"type": "content_block_delta", "index": 0,
                         "delta": {"type": "text_delta", "text": text}})
    accumulator.add({"type": "content_block_stop", "index": 0})
    accumulator.add({"type": "content_block_start", "index": 1, "content_block": {
        "type": "tool_use", "id": "t1", "name": "f", "input": {}}})
    for partial in partials:
        accumulator.add({"type": "content_block_delta", "index": 1,
                         "delta": {"type": "input_json_delta", "partial_json": partial}})
    accumulator.add({"type": "content_block_stop", "index": 1})
    accumulator.add({"type": "message_delta", "delta": {"stop_reason": "tool_use"}})
    accumulator.add({"type": "message_stop"})
    record: dict[str, Any] = {
        "nova.streaming": {"streamed": True, "chunk_count": 9},
        "gen_ai.response.choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": "".join(texts),
            "tool_calls": [{"id": "t1", "name": "f", "arguments": parse_tool_arguments(
                "".join(partials))}],
        }}],
    }
    attach_stream_fragments(record, accumulator)
    return record


@pytest.mark.parametrize("partials", [["", '{"a":', "1}"], [""]], ids=["arguments", "none"])
def test_messages_deltas_are_served_as_recorded(partials: list[str]) -> None:
    record = _anthropic_record(partials, ["Hel", "lo"])
    plan = StreamPlan(record)

    events = _anthropic_events(record, plan=plan)

    deltas = [e.delta for e in events if e.type == "content_block_delta"]
    assert [d.text for d in deltas if d.type == "text_delta"] == ["Hel", "lo"]
    assert [d.partial_json for d in deltas if d.type == "input_json_delta"] == partials
    assert plan.outcome() == "exact"


def test_a_redacted_record_is_not_served_as_exact() -> None:
    record = _anthropic_record(['{"a":1}'], ["a secret"])
    record["gen_ai.response.choices"][0]["message"]["content"] = "[REDACTED]"
    plan = StreamPlan(record)
    _anthropic_events(record, plan=plan)
    assert plan.outcome() == "differs"


def test_a_stream_served_from_a_record_that_kept_none_is_not_compared() -> None:
    """A plan exists only for a call served as a stream."""
    record = _anthropic_record(['{"a":1}'], ["x"])
    del record["nova.streaming"], record["extensions"]
    plan = StreamPlan(record)
    _anthropic_events(record, plan=plan)
    assert plan.outcome() == "unrecorded"


def test_two_identical_responses_tool_calls_are_each_cut_as_recorded() -> None:
    call = {"id": "", "name": "f", "arguments": {"a": 1}}
    record = {
        "gen_ai.response.choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None, "tool_calls": [call, call]}}],
        "extensions": {_stream_fragments.STREAM_FRAGMENTS_EXT: {
            "fragments": [[0, 0, 3], [0, 0, 4], [0, 1, 7]],
            "argument_styles": [[0, 0, "compact"], [0, 1, "compact"]],
        }},
    }
    plan = StreamPlan(record)

    events = _responses_events(record, plan=plan)

    deltas = [e.delta for e in events if e.type == "response.function_call_arguments.delta"]
    assert deltas == ['{"a', '":1}', '{"a":1}']
    # Written by hand without the chunk kinds: the strings match, the chunks were not compared.
    assert plan.outcome() == "unrecorded"


def test_a_stream_too_long_to_keep_says_so_and_offers_no_false_remedy() -> None:
    record = _anthropic_record(['{"a":1}'], ["x"])
    record["extensions"][_stream_fragments.STREAM_FRAGMENTS_EXT] = {
        "fragments": [], "argument_styles": [], "truncated": True,
    }
    plan = StreamPlan(record)
    _anthropic_events(record, plan=plan)
    check = stream_bytes_check([{"event": "stream_served", "bytes": plan.outcome()}])
    assert check is not None and check.equal is None
    assert check.note is not None
    assert "more than 20000 fragments" in check.note
    assert "re-recording does not help" in check.note


# ── golden records: written by an earlier recorder, and by this one ──────────

#: ``agent.py`` and one streamed call's ``model-calls.jsonl`` as written before the
#: stream cuts were recorded (``before-``) and since (``with-``). The server answer
#: that produced them is ``_chat_events(GOLDEN_ARGUMENTS)``.
GOLDEN = REPO / "tests" / "fixtures" / "streamed-replay"
GOLDEN_ARGUMENTS = ['{"city":"Paris",', '"days":2}']
OLD_REASON = (
    "recorded before stream chunks were kept, or by a recorder that does not keep them; "
    "re-record to compare"
)


def _replay_golden(
    env: dict[str, Path], server: _Server, records: str
) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    """Replay a capsule holding the golden *records*, with ``--require-faithful``."""
    env["agent"].write_text((GOLDEN / "agent.py").read_text())
    server.events = _chat_events(GOLDEN_ARGUMENTS)
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    (current,) = _records(capsule)
    (capsule / "model-calls.jsonl").write_text((GOLDEN / records).read_text())

    result = runner.invoke(
        app, ["replay", str(capsule), "-o", str(env["replays"]), "--require-faithful"]
    )

    (replay_dir,) = list(env["replays"].iterdir())
    replay = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    jsonschema.validate(replay, _RESULT_SCHEMA)
    assert server.hits == 1, "the replay reached the server"
    return result, replay["fidelity"], current


def test_an_old_capsule_reads_not_compared_and_says_why_and_what_to_do(
    env: dict[str, Path], server: _Server
) -> None:
    result, fidelity, _ = _replay_golden(env, server, "before-stream-fragments.model-calls.jsonl")

    assert result.exit_code == 4, result.output
    assert fidelity["verdict"] == "not_compared", fidelity
    assert OLD_REASON in fidelity["reason"]
    (check,) = [c for c in fidelity["checks"] if c["name"] == "stream_bytes"]
    assert OLD_REASON in check["note"]
    assert OLD_REASON in " ".join(result.output.split())
    assert [c["name"] for c in fidelity["checks"]
            if c["equal"] is False and not c.get("advisory")] == []


def test_a_capsule_recorded_now_has_its_stream_compared(
    env: dict[str, Path], server: _Server
) -> None:
    """Its stream is judged equal. Its agent leaves the tool call unanswered and did not
    force it, so whether that tool ran is not known, and only that withholds ``faithful``."""
    result, fidelity, current = _replay_golden(
        env, server, "with-stream-fragments.model-calls.jsonl"
    )

    checks = {c["name"]: c for c in fidelity["checks"]}
    assert checks["stream_bytes"]["equal"] is True, fidelity
    assert result.exit_code == 4, result.output
    assert fidelity["verdict"] == "not_compared", fidelity
    assert "'get_weather' may have run live" in fidelity["reason"]
    assert [n for n, c in checks.items() if c["equal"] is False] == []
    golden = json.loads((GOLDEN / "with-stream-fragments.model-calls.jsonl").read_text())
    assert current["extensions"][EXT] == golden["extensions"][EXT]
