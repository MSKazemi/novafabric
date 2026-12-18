"""A call that streams where the record did not is a divergence, and the reverse.

Registered in ``PREREGISTRATION-stream-followups.md``, part D.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("openai")

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

runner = CliRunner()

#: Writes the same output whether it asks for a stream or not, so only the check for the
#: mismatch itself can fail the verdict.
AGENT = """
import json, os
import openai

client = openai.OpenAI(
    api_key="sk-test-not-a-key", base_url=os.environ["AGENT_URL"], max_retries=0
)
messages = [{"role": "user", "content": "q"}]
if os.environ["AGENT_STREAM"] == "1":
    reply = client.chat.completions.create(model="m", messages=messages, stream=True)
    text = "".join(c.delta.content or "" for chunk in reply for c in chunk.choices)
else:
    reply = client.chat.completions.create(model="m", messages=messages)
    text = reply.choices[0].message.content
with open(os.environ["AGENT_OUT"], "w") as handle:
    json.dump({"text": text}, handle)
"""


class _Server:
    def __init__(self) -> None:
        self.hits = 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 -- http.server API
                ask = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))))
                owner.hits += 1
                base = {"id": "c1", "created": 0, "model": "m"}
                if ask.get("stream"):
                    chunks = [
                        {**base, "object": "chat.completion.chunk",
                         "choices": [{"index": 0, "delta": d, "finish_reason": f}]}
                        for d, f in (({"role": "assistant", "content": "hi"}, None),
                                     ({}, "stop"))
                    ]
                    raw = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
                    raw, kind = raw + "data: [DONE]\n\n", "text/event-stream"
                else:
                    message = {"role": "assistant", "content": "hi"}
                    raw, kind = json.dumps({
                        **base, "object": "chat.completion",
                        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                    }), "application/json"
                body = raw.encode()
                self.send_response(200)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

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


@pytest.mark.parametrize("permissive", [False, True], ids=["strict", "permissive"])
@pytest.mark.parametrize(
    ("captured", "replayed"), [("0", "1"), ("1", "0"), ("0", "0"), ("1", "1")],
    ids=["streams-now", "stopped-streaming", "control-plain", "control-streamed"],
)
def test_a_stream_the_record_does_not_match_is_a_divergence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _Server,
    captured: str, replayed: str, permissive: bool,
) -> None:
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT)
    out = tmp_path / "out.json"
    monkeypatch.setenv("AGENT_OUT", str(out))
    monkeypatch.setenv("AGENT_URL", server.url)
    monkeypatch.setenv("AGENT_STREAM", captured)
    for var in ("FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(var, raising=False)
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    result = runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    monkeypatch.setenv("AGENT_STREAM", replayed)

    args = ["replay", str(capsule), "-o", str(replays)]
    runner.invoke(app, args + (["--permissive"] if permissive else []))

    (replay_dir,) = list(replays.iterdir())
    replay = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    kinds = [d["kind"] for d in replay["replay_contract"]["divergences"]]
    assert server.hits == 1, "the replay reached the server"
    refused = captured != replayed and not permissive
    assert replay["model_calls_unmatched"] == int(refused)
    if captured == replayed:
        assert kinds == []
        assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    else:
        # A refused call also leaves its recorded response unconsumed.
        unconsumed = [] if permissive else ["model_calls_unconsumed"]
        assert kinds == ["stream_mismatch", *unconsumed], replay["replay_contract"]
        assert replay["fidelity"]["verdict"] == "diverged", replay["fidelity"]


@pytest.mark.parametrize("marked", [True, False], ids=["says-not-streamed", "does-not-say"])
def test_only_a_record_that_says_it_was_not_streamed_diverges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _Server, marked: bool
) -> None:
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT)
    monkeypatch.setenv("AGENT_OUT", str(tmp_path / "out.json"))
    monkeypatch.setenv("AGENT_URL", server.url)
    monkeypatch.setenv("AGENT_STREAM", "0")
    for var in ("FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(var, raising=False)
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    result = runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    path = capsule / "model-calls.jsonl"
    (record,) = [json.loads(line) for line in path.read_text().splitlines()]
    assert record["extensions"]["io.novafabric.streamed"] is False
    if not marked:  # as capture wrote it before it said so
        del record["extensions"]["io.novafabric.streamed"]
        path.write_text(json.dumps(record) + "\n")
    monkeypatch.setenv("AGENT_STREAM", "1")

    runner.invoke(app, ["replay", str(capsule), "-o", str(replays)])

    (replay_dir,) = list(replays.iterdir())
    replay = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    kinds = [d["kind"] for d in replay["replay_contract"]["divergences"]]
    checks = {c["name"]: c for c in replay["fidelity"]["checks"]}
    assert server.hits == 1, "the replay reached the server"
    if marked:
        assert kinds == ["stream_mismatch", "model_calls_unconsumed"]
        assert replay["fidelity"]["verdict"] == "diverged", replay["fidelity"]
    else:
        assert kinds == [], replay["replay_contract"]
        assert checks["stream_bytes"]["equal"] is None, checks["stream_bytes"]
        assert replay["fidelity"]["verdict"] == "not_compared", replay["fidelity"]
