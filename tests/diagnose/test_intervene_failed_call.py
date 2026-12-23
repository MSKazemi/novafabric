"""Intervention replay on a model call whose answer the substitution cannot change.

Clearing an SDK call's error leaves neither a reply nor an error to serve; a wire
call is answered from its recorded response bytes; a recorded SDK error is raised
whatever reply is substituted; a call recorded without a response has nothing to
serve; Bedrock refuses a reply of another length; and replay reads only some fields
of a record. In each the substitution never reaches the re-run, and the result has to
say that. Loopback only.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay._substitution_delivery import undelivered_note

runner = CliRunner()

_BODY = b'{"error":{"message":"bad request","type":"invalid_request_error"}}'


_OK = json.dumps({
    "id": "c", "object": "chat.completion", "created": 0, "model": "m",
    "choices": [{"index": 0, "finish_reason": "stop",
                 "message": {"role": "assistant", "content": "RECORDED"}}],
}).encode()
#: One delivered chunk, then an error event: the SDK raises part-way through.
_BROKEN_STREAM = (
    b'data: {"id":"c","object":"chat.completion.chunk","created":0,"model":"m","choices":'
    b'[{"index":0,"delta":{"role":"assistant","content":"par"},"finish_reason":null}]}\n\n'
    b'data: {"error":{"message":"boom","type":"server_error"}}\n\n'
)


_CONVERSE = json.dumps({
    "output": {"message": {"role": "assistant", "content": [{"text": "RECORDED"}]}},
    "stopReason": "end_turn",
    "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
    "metrics": {"latencyMs": 1},
}).encode()


class _BadRequest(BaseHTTPRequestHandler):
    """Answers 400; ``/ok/`` paths and Bedrock ``converse`` answer 200; a ``stream``
    request breaks part-way."""

    def do_POST(self) -> None:
        sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if json.loads(sent).get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(_BROKEN_STREAM)
            return
        status, body = (200, _OK) if "/ok/" in self.path else (400, _BODY)
        if self.path.endswith("/converse"):
            status, body = 200, _CONVERSE
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def base_url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BadRequest)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()


def test_a_cleared_error_with_nothing_to_serve_is_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    pytest.importorskip("openai")
    work = tmp_path / "work"
    work.mkdir()
    (work / "agent.py").write_text(
        "from openai import OpenAI\n"
        f"client = OpenAI(base_url={base_url!r}, api_key='k', max_retries=0)\n"
        "client.chat.completions.create(\n"
        "    model='m', messages=[{'role': 'user', 'content': 'hi'}])\n"
    )
    monkeypatch.chdir(work)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    runner.invoke(app, ["capture", "--", sys.executable, "agent.py"])
    capsule = next((tmp_path / "capsules").iterdir())

    diagnosed = runner.invoke(
        app,
        ["diagnose", capsule.name, "--capsule-dir", str(tmp_path / "capsules"), "--intervene",
         "--replay-dir", str(tmp_path / "replays"), "--output", "json"],
    )

    assert diagnosed.exit_code == 0, diagnosed.output
    verification = json.loads(diagnosed.stdout[diagnosed.stdout.index("{"):])["verification"]
    assert verification["verdict"] == "INCONCLUSIVE"
    assert "leaves no reply for replay to serve" in verification["reason"]
    result = next((tmp_path / "replays").glob("*/replay_result.yaml")).read_text()
    intervention = yaml.safe_load(result)["intervention"]
    assert intervention["substitution_delivered_to_workload"] is False
    assert "neither a reply nor an error" in intervention["substitution_note"]
    (message,) = intervention["model_call_messages"]
    assert "capsule recorded 1, of which the substitution left one" in message
    assert "capsule recorded 0" not in result


_REQUEST = "{'model': 'm', 'messages': [{'role': 'user', 'content': 'hi'}]}"

#: Each makes one call to ``URL`` outside any SDK and fails on an HTTP error.
_WIRE_AGENTS = {
    "httpx": f"import httpx\nhttpx.post(URL, json={_REQUEST}).raise_for_status()\n",
    "requests": f"import requests\nrequests.post(URL, json={_REQUEST}).raise_for_status()\n",
    "aiohttp": (
        "import asyncio, aiohttp\n"
        "async def main():\n"
        "    async with aiohttp.ClientSession() as session:\n"
        f"        async with session.post(URL, json={_REQUEST}) as reply:\n"
        "            await reply.read()\n"
        "            reply.raise_for_status()\n"
        "asyncio.run(main())\n"
    ),
}


def _capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    (work / "agent.py").write_text(agent)
    monkeypatch.chdir(work)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    runner.invoke(app, ["capture", "--", sys.executable, "agent.py"])
    return next((tmp_path / "capsules").iterdir())


def _register(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    """Make the loopback server a model host of the URL registry."""
    registry = tmp_path / "url_registry.yaml"
    registry.write_text(yaml.safe_dump({"schema_version": "0.1.0", "patterns": [
        {"match": url.split("/")[2], "gen_ai_system": "openai"}]}))
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))


def _intervene(tmp_path: Path, capsule: Path, substitution: dict[str, object]) -> dict[str, object]:
    """``nova replay --mode intervention`` on the first call: the ``intervention`` block."""
    tmp_path.mkdir(exist_ok=True)
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.safe_dump(
        {"target": {"stream": "model-calls", "event_index": 0}, **substitution}))
    replays = tmp_path / "spec-replays"
    replayed = runner.invoke(
        app,
        ["replay", capsule.name, "--mode", "intervention", "--intervention-file", str(spec),
         "--output-dir", str(replays)],
    )
    (result,) = replays.glob("*/replay_result.yaml")
    loaded = yaml.safe_load(result.read_text())
    return {**loaded["intervention"], "exit_code": loaded["exit_code"], "printed": replayed.output}


@pytest.mark.parametrize("library", sorted(_WIRE_AGENTS))
def test_a_wire_call_served_from_its_recorded_bytes_is_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str, library: str
) -> None:
    pytest.importorskip(library)
    if library == "aiohttp":  # aiohttp records a response only with the content opt-in
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    url = f"{base_url}/chat/completions"
    _register(tmp_path, monkeypatch, url)
    capsule = _capture(tmp_path, monkeypatch, f"URL = {url!r}\n" + _WIRE_AGENTS[library])

    diagnosed = runner.invoke(
        app,
        ["diagnose", capsule.name, "--capsule-dir", str(tmp_path / "capsules"), "--intervene",
         "--replay-dir", str(tmp_path / "replays"), "--output", "json"],
    )

    assert diagnosed.exit_code == 0, diagnosed.output
    verification = json.loads(diagnosed.stdout[diagnosed.stdout.index("{"):])["verification"]
    assert verification["verdict"] == "INCONCLUSIVE", verification
    assert "its recorded response (HTTP 400)" in verification["reason"]
    result = next((tmp_path / "replays").glob("*/replay_result.yaml")).read_text()
    intervention = yaml.safe_load(result)["intervention"]
    assert intervention["substitution_delivered_to_workload"] is False
    assert "its recorded response (HTTP 400)" in intervention["substitution_note"]
    assert intervention["model_calls_live"] == 0


def test_a_reply_substituted_on_a_failed_call_is_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    pytest.importorskip("openai")
    capsule = _capture(tmp_path, monkeypatch, (
        "from openai import OpenAI\n"
        f"client = OpenAI(base_url={base_url!r}, api_key='k', max_retries=0)\n"
        f"client.chat.completions.create(**{_REQUEST})\n"
    ))

    intervention = _intervene(tmp_path, capsule, {"replace_model_response": "SUBSTITUTED"})

    assert intervention["substitution_delivered_to_workload"] is False
    assert "its recorded failure" in str(intervention["substitution_note"])
    assert "substitution not delivered" in str(intervention["printed"])


def test_a_reply_substituted_on_a_broken_stream_reaches_the_workload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    """Control: the delivered chunks are built from the reply, so the workload gets
    the substituted one before the recorded error is raised."""
    pytest.importorskip("openai")
    capsule = _capture(tmp_path, monkeypatch, (
        "from openai import OpenAI\n"
        f"client = OpenAI(base_url={base_url!r}, api_key='k', max_retries=0)\n"
        f"for chunk in client.chat.completions.create(**{_REQUEST}, stream=True):\n"
        "    open('seen.txt', 'a').write(chunk.choices[0].delta.content + ';')\n"
    ))

    intervention = _intervene(tmp_path, capsule, {"replace_model_response": "SUBSTITUTED"})

    assert (tmp_path / "work" / "seen.txt").read_text() == "par;SUBSTITUTED;"
    assert intervention["substitution_delivered_to_workload"] is True
    assert "substitution_note" not in intervention


def test_only_a_rewritten_recorded_response_reaches_a_wire_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    """A wire call's reply fields are not served; its recorded response is (control)."""
    pytest.importorskip("httpx")
    url = f"{base_url}/ok/chat/completions"
    _register(tmp_path, monkeypatch, url)
    capsule = _capture(tmp_path, monkeypatch, (
        "import httpx\n"
        f"reply = httpx.post({url!r}, json={_REQUEST}).json()\n"
        "raise SystemExit(reply['choices'][0]['message']['content'] != 'SUBSTITUTED')\n"
    ))
    record = json.loads((capsule / "model-calls.jsonl").read_text().splitlines()[0])

    ignored = _intervene(tmp_path / "ignored", capsule, {"replace_model_response": "SUBSTITUTED"})
    extensions = record["extensions"]
    response = extensions["io.novafabric.wire.response"]
    response["chunks"] = [c.replace("RECORDED", "SUBSTITUTED") for c in response["chunks"]]
    delivered = _intervene(tmp_path, capsule, {"mutate_payload": {"extensions": extensions}})

    assert ignored["substitution_delivered_to_workload"] is False
    assert ignored["exit_code"] == 1
    assert delivered["substitution_delivered_to_workload"] is True
    assert delivered["exit_code"] == 0


#: Writes the reply the workload was given to ``seen.txt``.
_SEEN = "open('seen.txt', 'w').write({})\n"


def _seen(tmp_path: Path) -> str:
    return (tmp_path / "work" / "seen.txt").read_text()


def _sdk_agent(base_url: str) -> str:
    return (
        "from openai import OpenAI\n"
        f"client = OpenAI(base_url={base_url!r}, api_key='k', max_retries=0)\n"
    )


def test_a_call_recorded_without_a_response_is_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    """aiohttp at the default capture level: the re-run refuses the call, both when
    ``diagnose`` clears its error and when a reply is put on it."""
    pytest.importorskip("aiohttp")
    url = f"{base_url}/chat/completions"
    _register(tmp_path, monkeypatch, url)
    capsule = _capture(tmp_path, monkeypatch, f"URL = {url!r}\n" + _WIRE_AGENTS["aiohttp"])

    diagnosed = runner.invoke(
        app,
        ["diagnose", capsule.name, "--capsule-dir", str(tmp_path / "capsules"), "--intervene",
         "--replay-dir", str(tmp_path / "replays"), "--output", "json"],
    )
    replaced = _intervene(tmp_path, capsule, {"replace_model_response": "SUBSTITUTED"})

    assert diagnosed.exit_code == 0, diagnosed.output
    verification = json.loads(diagnosed.stdout[diagnosed.stdout.index("{"):])["verification"]
    assert verification["verdict"] == "INCONCLUSIVE", verification
    assert "capture recorded no response" in verification["reason"]
    result = next((tmp_path / "replays").glob("*/replay_result.yaml")).read_text()
    assert yaml.safe_load(result)["intervention"]["substitution_delivered_to_workload"] is False
    assert replaced["substitution_delivered_to_workload"] is False
    assert "capture recorded no response" in str(replaced["substitution_note"])


def test_a_reply_an_sdk_call_takes_from_such_a_record_is_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    """Control: the reply put on the unrecorded aiohttp call is queued for the SDK,
    and here an SDK call takes it."""
    pytest.importorskip("aiohttp")
    pytest.importorskip("openai")
    url = f"{base_url}/ok/chat/completions"
    _register(tmp_path, monkeypatch, url)
    capsule = _capture(tmp_path, monkeypatch, (
        "import asyncio, aiohttp\n"
        "async def main():\n"
        "    async with aiohttp.ClientSession() as session:\n"
        f"        async with session.post({url!r}, json={_REQUEST}) as reply:\n"
        "            await reply.read()\n"
        "try:\n"
        "    asyncio.run(main())\n"
        "except Exception:\n"
        "    pass\n"
        + _sdk_agent(f"{base_url}/ok")
        + f"reply = client.chat.completions.create(**{_REQUEST})\n"
        + _SEEN.format("reply.choices[0].message.content")
    ))

    intervention = _intervene(tmp_path, capsule, {"replace_model_response": "SUBSTITUTED"})

    assert _seen(tmp_path) == "SUBSTITUTED"
    assert intervention["substitution_delivered_to_workload"] is True


def test_a_bedrock_reply_of_another_length_is_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    """Replay refuses it: the recorded content blocks no longer add up. One of the
    recorded length is served (control)."""
    pytest.importorskip("boto3")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    for name, value in {
        "AWS_ENDPOINT_URL_BEDROCK_RUNTIME": base_url.removesuffix("/v1"),
        "AWS_ACCESS_KEY_ID": "loopback", "AWS_SECRET_ACCESS_KEY": "loopback",
        "AWS_EC2_METADATA_DISABLED": "true", "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
    }.items():
        monkeypatch.setenv(name, value)
    capsule = _capture(tmp_path, monkeypatch, (
        "import boto3\n"
        "reply = boto3.client('bedrock-runtime').converse(\n"
        "    modelId='m', messages=[{'role': 'user', 'content': [{'text': 'hi'}]}])\n"
        + _SEEN.format("reply['output']['message']['content'][0]['text']")
    ))
    (tmp_path / "work" / "seen.txt").unlink()

    refused = _intervene(tmp_path / "other", capsule, {"replace_model_response": "SUBSTITUTED"})
    assert not (tmp_path / "work" / "seen.txt").exists()
    served = _intervene(tmp_path, capsule, {"replace_model_response": "REPLACED"})

    assert refused["substitution_delivered_to_workload"] is False
    assert "content-block layout" in str(refused["substitution_note"])
    assert _seen(tmp_path) == "REPLACED"
    assert served["substitution_delivered_to_workload"] is True


def test_an_edit_of_only_the_error_block_is_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    """The SDK exception is rebuilt from the recorded SDK detail, not from ``error``;
    an edit of that detail is raised (control)."""
    pytest.importorskip("openai")
    capsule = _capture(tmp_path, monkeypatch, (
        "import openai\n" + _sdk_agent(base_url)
        + "try:\n"
        + f"    client.chat.completions.create(**{_REQUEST})\n"
        + "except openai.BadRequestError as exc:\n"
        + "    " + _SEEN.format("str(exc)")
    ))
    (tmp_path / "work" / "seen.txt").unlink()
    record = json.loads((capsule / "model-calls.jsonl").read_text().splitlines()[0])
    error = {**record["error"], "message": "SUBSTITUTED"}
    extensions = record["extensions"]
    extensions["io.novafabric.sdk_error"]["message"] = "SUBSTITUTED"

    ignored = _intervene(tmp_path / "ignored", capsule, {"mutate_payload": {"error": error}})
    assert "bad request" in _seen(tmp_path)
    delivered = _intervene(tmp_path, capsule, {"mutate_payload": {"extensions": extensions}})

    assert ignored["substitution_delivered_to_workload"] is False
    assert "its recorded failure" in str(ignored["substitution_note"])
    assert _seen(tmp_path) == "SUBSTITUTED"
    assert delivered["substitution_delivered_to_workload"] is True


def test_an_edit_of_fields_replay_does_not_serve_is_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    """A successful call is served from its reply fields; another field changes
    nothing the workload receives. A substituted reply does (control)."""
    pytest.importorskip("openai")
    capsule = _capture(tmp_path, monkeypatch, (
        _sdk_agent(f"{base_url}/ok")
        + f"reply = client.chat.completions.create(**{_REQUEST})\n"
        + _SEEN.format("reply.choices[0].message.content")
    ))
    (tmp_path / "work" / "seen.txt").unlink()

    ignored = _intervene(tmp_path / "ignored", capsule, {"mutate_payload": {
        "endpoint": "http://elsewhere.invalid/", "gen_ai.response.finish_reasons": ["length"]}})
    assert _seen(tmp_path) == "RECORDED"
    delivered = _intervene(tmp_path, capsule, {"replace_model_response": "SUBSTITUTED"})

    assert ignored["substitution_delivered_to_workload"] is False
    assert "the recorded fields it serves" in str(ignored["substitution_note"])
    assert _seen(tmp_path) == "SUBSTITUTED"
    assert delivered["substitution_delivered_to_workload"] is True


def test_a_call_no_replay_queue_holds_is_not_delivered() -> None:
    """A failed call of a provider no queue serves; a served call is the control."""
    failed = {"model_call_id": "a", "gen_ai.system": "cohere", "status": "error",
              "error": {"type": "BadRequestError", "message": "bad"}}
    served = {"model_call_id": "a", "gen_ai.system": "openai", "status": "success",
              "gen_ai.response.choices": [{"message": {"content": "RECORDED"}}]}

    def note(record: dict[str, object]) -> str | None:
        changed = {**record, "gen_ai.response.choices": [{"message": {"content": "NEW"}}]}
        return undelivered_note([record], [changed], 0, [])

    assert "no replay queue holds" in str(note(failed))
    assert note(served) is None


@pytest.mark.parametrize("intervene", ["diagnose", "replace_model_response"])
def test_a_record_replay_never_queues_is_not_tested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str, intervene: str
) -> None:
    """A re-run that makes no call and still fails must not read as a refuted
    hypothesis when the substitution could never reach it."""
    pytest.importorskip("openai")
    capsule = _capture(tmp_path, monkeypatch, (
        "import os\n"
        "if os.path.exists('called'):\n"
        "    raise SystemExit(1)\n"
        "open('called', 'w').close()\n"
        + _sdk_agent(base_url)
        + f"client.chat.completions.create(**{_REQUEST})\n"
    ))
    calls = capsule / "model-calls.jsonl"
    records = [json.loads(line) for line in calls.read_text().splitlines()]
    for record in records:  # a provider no replay queue serves
        record["gen_ai.system"] = "cohere"
    calls.write_text("".join(json.dumps(record) + "\n" for record in records))

    if intervene == "diagnose":
        diagnosed = runner.invoke(
            app,
            ["diagnose", capsule.name, "--capsule-dir", str(tmp_path / "capsules"),
             "--intervene", "--replay-dir", str(tmp_path / "replays"), "--output", "json"],
        )
        assert diagnosed.exit_code == 0, diagnosed.output
        verification = json.loads(diagnosed.stdout[diagnosed.stdout.index("{"):])["verification"]
        assert verification["verdict"] == "INCONCLUSIVE", verification
        result = next((tmp_path / "replays").glob("*/replay_result.yaml")).read_text()
        intervention = yaml.safe_load(result)["intervention"]
    else:
        intervention = _intervene(tmp_path, capsule, {"replace_model_response": "SUBSTITUTED"})

    assert intervention["substitution_delivered_to_workload"] is False
    assert "no replay queue holds" in str(intervention["substitution_note"])
