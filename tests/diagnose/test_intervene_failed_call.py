"""Intervention replay on a model call whose answer the substitution cannot change.

Clearing an SDK call's error leaves neither a reply nor an error to serve; a wire
call is answered from its recorded response bytes; a recorded SDK error is raised
whatever reply is substituted. In each the substitution never reaches the re-run,
and the result has to say that. Loopback only.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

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


class _BadRequest(BaseHTTPRequestHandler):
    """Answers 400; ``/ok/`` paths answer 200; a ``stream`` request breaks part-way."""

    def do_POST(self) -> None:
        sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if json.loads(sent).get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(_BROKEN_STREAM)
            return
        status, body = (200, _OK) if "/ok/" in self.path else (400, _BODY)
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
