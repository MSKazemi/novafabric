"""ADR-0324: a compressed streamed reply is recorded, and replayed as identity text.

Real model APIs answer SSE with ``content-encoding: gzip``. The wire hooks used to
record no body for such a stream, so it had no usage and strict replay refused it. An
agent process streams from an in-process server that compresses and flushes each event,
over ``httpx`` and ``requests``; mocked replay then serves the capsule with no server call.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from _wire_agent import write_registry
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("httpx")
pytest.importorskip("requests")

runner = CliRunner()

AGENT = r'''
import json, os, threading, zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import requests

ENCODING = os.environ["ENCODING"]
CANNED = os.environ["WIRE_CANNED"]
EVENTS = [
    {"type": "message_start", "message": {"type": "message",
                                          "usage": {"input_tokens": 11, "output_tokens": 1}}},
    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": CANNED + " é"}},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
     "usage": {"output_tokens": 42}},
]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        self.rfile.read(int(self.headers["content-length"]))
        with open(os.environ["AGENT_SIDE"], "a") as fh:
            fh.write("server\n")
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-encoding", ENCODING)
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        packer = zlib.compressobj(wbits=31 if ENCODING == "gzip" else 15)
        pieces = [packer.compress(f"data: {json.dumps(e, ensure_ascii=False)}\n\n".encode())
                  + packer.flush(zlib.Z_SYNC_FLUSH) for e in EVENTS]
        for piece in [*pieces, packer.flush()]:
            self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
        self.wfile.write(b"0\r\n\r\n")

    def log_message(self, *a):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{server.server_address[1]}/mistral/v1/chat/completions"
BODY = {"model": "m", "stream": True, "messages": []}

out = {}
with httpx.Client() as client:
    with client.stream("POST", URL, json=BODY) as reply:
        out["httpx"] = [line for line in reply.iter_lines() if line]
with requests.post(URL, json=BODY, stream=True, timeout=10) as reply:
    out["requests"] = [line.decode() for line in reply.iter_lines() if line]
with open(os.environ["AGENT_OUT"], "w") as fh:
    json.dump(out, fh)
'''


@pytest.mark.parametrize("encoding", ["gzip", "deflate"])
def test_a_compressed_stream_is_recorded_and_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, encoding: str
) -> None:
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT, encoding="utf-8")
    out, side = tmp_path / "out.json", tmp_path / "side.log"
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(write_registry(tmp_path)))
    monkeypatch.setenv("AGENT_OUT", str(out))
    monkeypatch.setenv("AGENT_SIDE", str(side))
    monkeypatch.setenv("ENCODING", encoding)
    for var in ("FORCE_COLOR", "COLORTERM", "NOVAFABRIC_CAPTURE_WIRE_RESPONSES",
                "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("WIRE_CANNED", "capture-answer")

    runs = tmp_path / "runs"
    result = runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)])
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    captured = json.loads(out.read_text())
    assert any("capture-answer é" in line for line in captured["httpx"])
    assert captured["requests"] == captured["httpx"]

    records: list[dict[str, Any]] = [
        json.loads(x) for x in (capsule / "model-calls.jsonl").read_text().splitlines()]
    assert len(records) == 2
    for record in records:
        assert "io.novafabric.response_not_recorded" not in record["extensions"]
        wire = record["extensions"]["io.novafabric.wire.response"]
        assert wire["streamed"] and wire["complete"]
        assert "content-encoding" not in dict(wire["headers"])
        assert "capture-answer é" in "".join(wire["chunks"])
        assert record["gen_ai.usage.input_tokens"] == 11
        assert record["gen_ai.usage.output_tokens"] == 42
        assert record["gen_ai.response.finish_reasons"] == ["stop"]

    out.unlink()
    side.unlink()
    monkeypatch.setenv("WIRE_CANNED", "REPLAY-LIVE-ANSWER")
    replays = tmp_path / "replays"
    result = runner.invoke(app, ["replay", str(capsule), "-o", str(replays)])
    (replay_dir,) = list(replays.iterdir())
    doc = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    assert result.exit_code == 0, (result.output, doc)
    assert json.loads(out.read_text()) == captured
    assert not side.exists()
    assert doc["model_calls_mocked"] == 2
    assert doc["replay_contract"]["divergences"] == []
