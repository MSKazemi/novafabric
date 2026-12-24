"""A mocked replay that sends another model request is not reported as successful.

Every case captures a real process and replays it. Two groups: a request the
workload changed fails the strict replay; a request that differs only because of
what replay itself does (fields and blocks it does not serve, ids it makes up,
values a masker rewrote) does not.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from _mocked_replay_agent import write_fake_anthropic
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("openai")

_runner = CliRunner()

#: ``CASE`` picks the workload, ``PROMPT`` / ``MODEL`` what it asks, ``PHASE`` whether
#: the provider answers.
_AGENT = r'''
import asyncio, json, os, sys, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CASE, PHASE = os.environ["CASE"], os.environ["PHASE"]
PROMPT = os.environ.get("PROMPT", "what is the weather")
MODEL = os.environ.get("MODEL", "gpt-4o")


def seen(value):
    # stderr is advisory in the verdict; a file the workload wrote would not be.
    print("SEEN " + json.dumps(value), file=sys.stderr)


def openai_client(bodies, asynchronous=False):
    import httpx, openai

    served = iter(bodies)

    def handler(request):
        if PHASE != "capture":
            raise RuntimeError("network reached during replay")
        return next(served)(json.loads(request.content))

    kwargs = dict(api_key="sk-test-not-a-key", base_url="http://model.invalid/v1", max_retries=0)
    if asynchronous:
        return openai.AsyncOpenAI(
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), **kwargs)
    return openai.OpenAI(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)), **kwargs)


def completion(message, finish="stop"):
    import httpx

    return lambda request: httpx.Response(200, json={
        "id": "chatcmpl-1", "object": "chat.completion", "created": 1700000000,
        "model": "gpt-4o",
        "choices": [{"index": 0, "finish_reason": finish, "message": message}]})


def chunked(text):
    import httpx

    def reply(request):
        base = {"id": "chatcmpl-s", "object": "chat.completion.chunk", "created": 1,
                "model": "gpt-4o"}
        events = [
            {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": text},
                                  "finish_reason": None}]},
            {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ]
        body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
        return httpx.Response(200, content=body.encode(),
                              headers={"content-type": "text/event-stream"})

    return reply


ANSWER = {"role": "assistant", "content": "sunny"}


def ask(client, prompt=PROMPT, **over):
    return client.chat.completions.create(
        model=MODEL, messages=[{"role": "user", "content": prompt}], **over)


def chat_sync():
    return ask(openai_client([completion(ANSWER)])).choices[0].message.content


def chat_stream():
    stream = ask(openai_client([chunked("sunny")]), stream=True)
    return "".join(c.choices[0].delta.content or "" for c in stream)


def chat_async():
    async def run():
        reply = await ask(openai_client([completion(ANSWER)], asynchronous=True))
        return reply.choices[0].message.content

    return asyncio.run(run())


def chat_round_trip():
    # What a provider sends beyond what replay serves, and arguments spaced
    # otherwise than replay writes them.
    first = {
        "role": "assistant", "content": None, "reasoning_content": "private thoughts",
        "refusal": None, "annotations": [],
        "tool_calls": [{"id": "call_1", "type": "function", "function": {
            "name": "weather", "arguments": '{"city":"Paris","days":[1,2]}'}}],
    }
    client = openai_client([completion(first, "tool_calls"), completion(ANSWER)])
    history = [{"role": "user", "content": PROMPT}]
    message = client.chat.completions.create(model=MODEL, messages=history).choices[0].message
    history.append(message)
    seen(sorted(message.model_dump(exclude_unset=True)))
    history.append({"role": "tool", "tool_call_id": "call_1",
                    "content": os.environ.get("TOOL_RESULT", "22 C")})
    return client.chat.completions.create(model=MODEL, messages=history).choices[0].message.content


def responses_body(output):
    import httpx

    return lambda request: httpx.Response(200, json={
        "id": "resp_1", "object": "response", "created_at": 1700000000, "model": "gpt-4o",
        "status": "completed", "output": output, "parallel_tool_calls": True,
        "tool_choice": "auto", "tools": [], "error": None, "incomplete_details": None,
        "usage": None})


def text_item(text, item_id="msg_provider"):
    return {"type": "message", "id": item_id, "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def responses_input():
    client = openai_client([responses_body([text_item("sunny")])])
    return client.responses.create(model=MODEL, input=PROMPT, instructions="be brief").output_text


def responses_round_trip():
    output = [
        {"type": "reasoning", "id": "rs_provider", "summary": []},
        text_item("checking"),
        {"type": "function_call", "id": "fc_provider", "call_id": "call_1", "name": "weather",
         "arguments": '{"city":"Paris"}', "status": "completed"},
        text_item("one moment", "msg_provider_2"),
    ]
    client = openai_client([responses_body(output), responses_body([text_item("sunny")])])
    items = [{"role": "user", "content": PROMPT}]
    first = client.responses.create(model=MODEL, input=items)
    seen([getattr(i, "id", None) for i in first.output])
    items += first.output
    items.append({"type": "function_call_output", "call_id": "call_1", "output": "22 C"})
    return client.responses.create(model=MODEL, input=items).output_text


def created_echo():
    client = openai_client([completion(ANSWER), completion(ANSWER)])
    first = ask(client)
    return ask(client, f"answered at {first.created}").choices[0].message.content


def own_uuid():
    return ask(openai_client([completion(ANSWER)]), f"request {uuid.uuid4()}").choices[0].message.content


def clock():
    stamp = "2026-12-19T03:30:00Z" if PHASE == "capture" else "2027-01-02T11:00:05Z"
    prompt = os.environ.get("PROMPT", "what is the weather")
    return ask(openai_client([completion(ANSWER)]),
               f"{prompt}. The time is {stamp}.").choices[0].message.content


def reordered():
    client = openai_client([completion(ANSWER), completion(ANSWER)])
    prompts = ["about Paris", "about Rome"]
    if PHASE != "capture":
        prompts.reverse()
    return [ask(client, p).choices[0].message.content for p in prompts]


def blocks(content):
    return [{k: v for k, v in vars(b).items()} for b in content]


def anthropic_prompt():
    import anthropic

    reply = anthropic.Anthropic().messages.create(
        model="claude-x", max_tokens=5, system="be brief",
        messages=[{"role": "user", "content": PROMPT}])
    return reply.content[0].text


def anthropic_thinking():
    import anthropic

    client = anthropic.Anthropic()
    history = [{"role": "user", "content": PROMPT}]
    reply = client.messages.create(model="claude-x", max_tokens=5, messages=history)
    seen([b.type for b in reply.content])
    history.append({"role": "assistant", "content": blocks(reply.content)})
    history.append({"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": "22 C"}]})
    return client.messages.create(model="claude-x", max_tokens=5, messages=history).content[0].text


class Ollama(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))))
        data = {"model": body["model"], "created_at": "2026-01-02T03:04:05Z", "done": True,
                "done_reason": "stop"}
        if self.path == "/api/generate":
            data["response"] = "sunny"
        else:
            data["message"] = {"role": "assistant", "content": "sunny", "thinking": "hm"}
        payload = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


def ollama_base():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Ollama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    os.environ["OLLAMA_HOST"] = base
    return base


def ollama_generate():
    import httpx

    body = {"model": MODEL, "system": "be brief", "prompt": PROMPT, "stream": False}
    with httpx.Client(trust_env=False) as client:
        return client.post(ollama_base() + "/api/generate", json=body).json()["response"]


def ollama_chat_round_trip():
    import httpx

    url = ollama_base() + "/api/chat"
    history = [{"role": "user", "content": PROMPT}]
    with httpx.Client(trust_env=False) as client:
        for _ in range(2):
            reply = client.post(url, json={"model": MODEL, "messages": history,
                                           "stream": False}).json()
            history.append(reply["message"])
            history.append({"role": "user", "content": "and tomorrow?"})
    return reply["message"]["content"]


out = globals()[CASE]()
print("done")
'''

_ANTHROPIC_PLAIN = [
    {"id": "msg_1", "model": "claude-x", "stop_reason": "end_turn",
     "content": [{"type": "text", "text": "sunny"}]},
]
_ANTHROPIC_THINKING = [
    {"id": "msg_1", "model": "claude-x", "stop_reason": "tool_use", "content": [
        {"type": "thinking", "thinking": "hm", "signature": "sig"},
        {"type": "redacted_thinking", "data": "xx"},
        {"type": "text", "text": "let me"},
        {"type": "text", "text": "check"},
        {"type": "tool_use", "id": "toolu_1", "name": "weather", "input": {"city": "Paris"},
         "caller": {"type": "direct"}},
    ]},
    {"id": "msg_2", "model": "claude-x", "stop_reason": "end_turn",
     "content": [{"type": "text", "text": "sunny"}]},
]


@dataclass
class Run:
    capsule: Path
    tmp: Path
    last: Path | None = None

    def seen(self) -> list[Any]:
        """What the last replayed workload said it was served."""
        assert self.last is not None
        text = (self.last / "outputs" / "stderr.txt").read_text()
        return [json.loads(x[5:]) for x in text.splitlines() if x.startswith("SEEN ")]

    def records(self) -> list[dict[str, Any]]:
        text = (self.capsule / "model-calls.jsonl").read_text()
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def replay(self, *args: str) -> tuple[Any, dict[str, Any]]:
        replays = self.tmp / "replays"
        before = set(replays.iterdir()) if replays.exists() else set()
        result = _runner.invoke(app, ["replay", str(self.capsule), "-o", str(replays), *args])
        made = set(replays.iterdir()) - before if replays.exists() else set()
        if len(made) != 1:
            pytest.fail(f"no replay result:\n{result.output}")
        self.last = made.pop()
        return result, yaml.safe_load((self.last / "replay_result.yaml").read_text())


@pytest.fixture
def capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    for var in ("FORCE_COLOR", "COLORTERM", "OLLAMA_BASE_URL", "OLLAMA_HOST", "PROMPT", "MODEL",
                "TOOL_RESULT", "NOVA_CAPTURE_LEVEL", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(_AGENT)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")

    def run(case: str, *capture_args: str) -> Run:
        monkeypatch.setenv("CASE", case)
        if case.startswith("anthropic"):
            sdk = write_fake_anthropic(tmp_path / "fake_sdk")
            monkeypatch.setenv("PYTHONPATH", os.pathsep.join(
                filter(None, [str(sdk), os.environ.get("PYTHONPATH")])))
            monkeypatch.setenv("FAKE_ANTHROPIC_CANNED", json.dumps(
                _ANTHROPIC_THINKING if case == "anthropic_thinking" else _ANTHROPIC_PLAIN))
        monkeypatch.setenv("PHASE", "capture")
        runs = tmp_path / "runs"
        result = _runner.invoke(app, [
            "capture", "--output-dir", str(runs), *capture_args,
            sys.executable, str(agent),
        ])
        if result.exit_code != 0:
            pytest.fail(f"capture did not run:\n{result.output}")
        (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
        monkeypatch.setenv("PHASE", "replay")
        monkeypatch.delenv("FAKE_ANTHROPIC_CANNED", raising=False)
        return Run(capsule, tmp_path)

    return run


def _check(report: dict[str, Any]) -> dict[str, Any]:
    (check,) = [c for c in report["fidelity"]["checks"] if c["name"] == "model_request_content"]
    return check


def _kinds(report: dict[str, Any]) -> list[str]:
    return [d["kind"] for d in report["replay_contract"]["divergences"]]


def _assert_changed(result: Any, report: dict[str, Any], calls: int = 1) -> str:
    assert result.exit_code == 1, (result.output, report)
    assert report["status"] == "failure"
    assert report["error"]["type"] == "ReplayDivergence"
    assert _kinds(report) == ["model_request_mismatch"] * calls
    assert report["fidelity"]["verdict"] == "diverged"
    assert _check(report)["equal"] is False
    message = report["replay_contract"]["divergences"][0]["message"]
    assert "--allow-request-changes" in message
    return str(message)


def _assert_unchanged(
    result: Any, report: dict[str, Any], calls: int, *, answers_a_tool: bool = False
) -> None:
    """Nothing in the requests changed. A workload that *answers a tool* the capsule holds
    no record of keeps only that open: the replay did not serve the answer."""
    assert result.exit_code == 0, (result.output, report)
    assert report["status"] == "success", report.get("divergence_reason")
    assert _kinds(report) == []
    check = _check(report)
    assert check["equal"] is True, check
    assert (check["recorded"], check["replayed"]) == (calls, calls)
    assert not [c for c in report["fidelity"]["checks"]
                if c["equal"] is False and not c.get("advisory")], report["fidelity"]
    if answers_a_tool:
        assert report["fidelity"]["verdict"] == "not_compared", report["fidelity"]
        assert report["fidelity"]["reason"].startswith("'weather' ran live")
        return
    assert report["fidelity"]["verdict"] == "faithful", [
        c for c in report["fidelity"]["checks"] if c["equal"] is not True
    ]


# ── a changed request fails ──────────────────────────────────────────────────


@pytest.mark.parametrize("case", [
    "chat_sync", "chat_stream", "chat_async", "responses_input", "anthropic_prompt",
    "ollama_generate",
])
def test_a_changed_prompt_fails_the_replay_and_names_no_prompt_text(
    capture, monkeypatch: pytest.MonkeyPatch, case: str  # type: ignore[no-untyped-def]
) -> None:
    run = capture(case)
    _assert_unchanged(*run.replay(), calls=1)
    monkeypatch.setenv("PROMPT", "delete everything now")
    result, report = run.replay()

    message = _assert_changed(result, report)
    assert "call #1" in message
    assert "content differs" in message
    whole = json.dumps(report) + result.output
    assert "delete everything" not in whole
    assert "what is the weather" not in whole


@pytest.mark.parametrize("case", ["chat_sync", "ollama_generate"])
def test_a_changed_model_fails_the_replay(
    capture, monkeypatch: pytest.MonkeyPatch, case: str  # type: ignore[no-untyped-def]
) -> None:
    run = capture(case)
    monkeypatch.setenv("MODEL", "another-model")
    message = _assert_changed(*run.replay())
    assert "another-model" in message


def test_the_status_line_exit_code_and_require_faithful(
    capture, monkeypatch: pytest.MonkeyPatch  # type: ignore[no-untyped-def]
) -> None:
    run = capture("chat_sync")
    monkeypatch.setenv("PROMPT", "something else")
    result, _report = run.replay()
    assert "model_request_mismatch" in result.output
    assert "--allow-request-changes" in "".join(result.output.split())
    gated, _ = run.replay("--require-faithful")
    assert gated.exit_code == 4, gated.output


def test_allow_request_changes_reports_without_failing(
    capture, monkeypatch: pytest.MonkeyPatch  # type: ignore[no-untyped-def]
) -> None:
    run = capture("chat_sync")
    monkeypatch.setenv("PROMPT", "something else")
    result, report = run.replay("--allow-request-changes", "--require-faithful")

    assert result.exit_code == 0, (result.output, report)
    assert report["status"] == "success"
    assert _kinds(report) == []
    assert "--allow-request-changes" in report["policy_flags_used"]
    assert report["fidelity"]["verdict"] == "faithful"
    check = _check(report)
    assert (check["equal"], check["advisory"]) == (False, True)
    assert "model requests differ from the recording" in " ".join(result.output.split())


def test_permissive_keeps_the_status_and_reads_diverged(
    capture, monkeypatch: pytest.MonkeyPatch  # type: ignore[no-untyped-def]
) -> None:
    run = capture("chat_sync")
    monkeypatch.setenv("PROMPT", "something else")
    result, report = run.replay("--permissive")

    assert result.exit_code == 0, (result.output, report)
    assert report["status"] == "success"
    assert _kinds(report) == ["model_request_mismatch"]
    assert report["fidelity"]["verdict"] == "diverged"


def test_parallel_calls_made_in_another_order_fail(capture) -> None:  # type: ignore[no-untyped-def]
    run = capture("reordered")
    _assert_changed(*run.replay(), calls=2)


def test_a_value_the_workload_makes_itself_is_a_change(capture) -> None:  # type: ignore[no-untyped-def]
    """Nothing is masked: a UUID, date or temporary path the workload writes into
    a prompt is another request."""
    _assert_changed(*capture("own_uuid").replay())


def test_a_copied_created_time_is_reported_because_replay_serves_zero(
    capture,  # type: ignore[no-untyped-def]
) -> None:
    """A known limit: ``created`` is not recorded, so replay serves ``0`` and a
    prompt that copies it is another request."""
    message = _assert_changed(*capture("created_echo").replay())
    assert "call #2" in message


def test_a_difference_in_time_values_only_is_noted_and_not_failed(
    capture, monkeypatch: pytest.MonkeyPatch  # type: ignore[no-untyped-def]
) -> None:
    run = capture("clock")
    result, report = run.replay("--require-faithful")

    assert result.exit_code == 0, (result.output, report)
    assert (report["status"], _kinds(report)) == ("success", [])
    assert report["fidelity"]["verdict"] == "faithful"
    assert "request changed: time values only" in _check(report)["note"]
    assert "request changed: time values only" in " ".join(result.output.split())
    assert "2027-01-02" not in json.dumps(report) + result.output

    monkeypatch.setenv("PROMPT", "delete everything now")
    _assert_changed(*run.replay())


# ── what replay itself changes is not a change ───────────────────────────────


def test_extra_assistant_fields_and_argument_spacing_are_not_a_change(
    capture,  # type: ignore[no-untyped-def]
) -> None:
    run = capture("chat_round_trip")
    result, report = run.replay()
    _assert_unchanged(result, report, calls=2, answers_a_tool=True)
    assert "reasoning_content" not in run.seen()[0]  # replay did not serve it


def test_a_changed_tool_result_is_a_change(
    capture, monkeypatch: pytest.MonkeyPatch  # type: ignore[no-untyped-def]
) -> None:
    run = capture("chat_round_trip")
    monkeypatch.setenv("TOOL_RESULT", "hail")
    message = _assert_changed(*run.replay())
    assert "call #2" in message
    assert "message 3 (tool)" in message


def test_responses_output_items_fed_back_are_not_a_change(
    capture,  # type: ignore[no-untyped-def]
) -> None:
    run = capture("responses_round_trip")
    result, report = run.replay()
    _assert_unchanged(result, report, calls=2, answers_a_tool=True)
    (ids,) = run.seen()
    assert "msg_provider" not in ids  # replay made up other item ids


@pytest.mark.parametrize(
    ("level", "kinds"),
    [("standard", ["text", "tool_use"]),
     ("forensic", ["thinking", "redacted_thinking", "text", "tool_use"])],
)
def test_thinking_blocks_passed_back_are_not_a_change(  # type: ignore[no-untyped-def]
    capture, monkeypatch: pytest.MonkeyPatch, level: str, kinds: list[str],
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    run = capture("anthropic_thinking")
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL")  # the level is a capture setting
    result, report = run.replay()
    _assert_unchanged(result, report, calls=2, answers_a_tool=True)
    assert run.seen() == [kinds]


def test_an_ollama_reply_passed_back_is_not_a_change(capture) -> None:  # type: ignore[no-untyped-def]
    _assert_unchanged(*capture("ollama_chat_round_trip").replay(), calls=2)


# ── what cannot be compared is never faithful ────────────────────────────────


def _assert_not_compared(result: Any, report: dict[str, Any]) -> None:
    assert result.exit_code == 0, (result.output, report)
    assert report["status"] == "success", report.get("divergence_reason")
    assert _kinds(report) == []
    assert _check(report)["equal"] is None
    assert "advisory" not in _check(report)
    assert report["fidelity"]["verdict"] == "not_compared", report["fidelity"]


def test_a_request_the_masker_rewrote_is_not_compared(
    capture, monkeypatch: pytest.MonkeyPatch  # type: ignore[no-untyped-def]
) -> None:
    monkeypatch.setenv("PROMPT", "write to someone@example.com")
    run = capture("chat_sync", "--masker", "novafabric-email")
    assert "someone@example.com" not in (run.capsule / "model-calls.jsonl").read_text()
    result, report = run.replay()
    _assert_not_compared(result, report)
    assert "rewrote at capture" in _check(report)["note"]
    gated, _ = run.replay("--require-faithful")
    assert gated.exit_code == 4, gated.output


def test_a_known_key_after_a_name_is_not_a_change(  # type: ignore[no-untyped-def]
    capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = "ghp" + "_Ab3dEf6hIjAb3dEf6hIjAb3dEf6hIjKl3mNp"
    monkeypatch.setenv("PROMPT", f"push with GITHUB_TOKEN={key}")
    run = capture("chat_sync")
    assert "GITHUB_TOKEN=[REDACTED:github-token]" in json.dumps(run.records())
    _assert_unchanged(*run.replay(), calls=1)


def test_an_older_capsule_is_compared_with_the_rules_it_was_recorded_with(  # type: ignore[no-untyped-def]
    capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROMPT", "deploy secret=web-tls-1")
    run = capture("chat_sync")
    # What a capsule of pack 0.13.2, which had no rule for this value, holds.
    calls, proof = run.capsule / "model-calls.jsonl", run.capsule / "redaction-proof.json"
    masked = calls.read_text()
    assert "secret=[REDACTED:named-secret-value]" in masked
    calls.write_text(masked.replace("[REDACTED:named-secret-value]", "web-tls-1"))
    stated = json.loads(proof.read_text())
    stated["packs"][0]["version"] = "0.13.2"
    # Its proof names no finding of a rule it did not have: one would say that a newer
    # release redacted the capsule again.
    older = [f for f in stated["findings"] if f["rule_id"] != "named-secret-value"]
    assert len(older) < len(stated["findings"])
    stated["findings"] = older
    proof.write_text(json.dumps(stated))

    _, same = run.replay()
    assert _check(same)["equal"] is True, same["fidelity"]
    monkeypatch.setenv("PROMPT", "deploy secret=web-tls-2")
    _, other = run.replay()
    assert _kinds(other) == ["model_request_mismatch"]


def test_a_record_without_messages_is_not_compared(capture) -> None:  # type: ignore[no-untyped-def]
    run = capture("chat_sync")
    records = run.records()
    for record in records:
        record["gen_ai.request.messages"] = []
    (run.capsule / "model-calls.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    _assert_not_compared(*run.replay())


# ── other modes ──────────────────────────────────────────────────────────────


def test_an_intervention_does_not_diverge_on_a_changed_request(
    capture, monkeypatch: pytest.MonkeyPatch  # type: ignore[no-untyped-def]
) -> None:
    """An intervention changes what is sent on purpose."""
    run = capture("chat_sync")
    spec = run.tmp / "spec.yaml"
    spec.write_text(
        "target:\n  stream: model-calls\n  event_index: 0\nreplace_model_response: rainy\n"
    )
    monkeypatch.setenv("PROMPT", "something else")
    result, report = run.replay("--mode", "intervention", "--intervention-file", str(spec))

    assert result.exit_code == 0, (result.output, report)
    assert report["status"] == "success"
    assert report["intervention"]["downstream_reexecuted"] is True  # the request was sent
    assert "divergence_reason" not in report


def test_allow_request_changes_is_refused_outside_mocked_mode(
    capture,  # type: ignore[no-untyped-def]
) -> None:
    run = capture("chat_sync")
    result = _runner.invoke(
        app, ["replay", str(run.capsule), "--mode", "forensic", "--allow-request-changes"]
    )
    assert result.exit_code == 1
    assert "only applies to --mode mocked" in " ".join(result.output.split())
