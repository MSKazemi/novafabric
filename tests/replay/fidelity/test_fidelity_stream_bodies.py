"""Ollama NDJSON and Bedrock event streams: the recorded bytes, or not compared.

Registered in ``PREREGISTRATION-stream-followups.md``, part B. The oracle for "the recorded
bytes" is what the loopback server sent, never anything read from NovaFabric.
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

from novafabric.capture.hooks._aws_eventstream import Decoder, encode_message
from novafabric.cli.main import app

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

runner = CliRunner()

OLLAMA_AGENT = """
import json, os
import httpx

body = b""
with httpx.Client() as client:
    url = os.environ["OLLAMA_BASE_URL"] + "/api/chat"
    ask = {"model": "m", "messages": [{"role": "user", "content": "q"}]}
    with client.stream("POST", url, json=ask) as reply:
        for piece in reply.iter_bytes():
            body += piece
text = "".join(json.loads(line)["message"]["content"] for line in body.splitlines())
with open(os.environ["AGENT_OUT"], "w") as handle:
    json.dump({"text": text}, handle)
# The bytes as they arrived, only where a test asks: without them the verdict on the bytes
# rests on ``stream_bytes`` alone.
if os.environ.get("AGENT_BODY"):
    with open(os.environ["AGENT_BODY"], "wb") as handle:
        handle.write(body)
"""

BEDROCK_AGENT = """
import json, os
import boto3
from botocore.config import Config

client = boto3.client(
    "bedrock-runtime", region_name="eu-central-1",
    endpoint_url=os.environ["AWS_ENDPOINT_URL_BEDROCK_RUNTIME"],
    aws_access_key_id="AKIAIOSFODNN7EXAMPLE", aws_secret_access_key="not-a-secret",
    config=Config(retries={"max_attempts": 1, "mode": "standard"}),
)
reply = client.converse_stream(
    modelId="fidelity.model-v1", messages=[{"role": "user", "content": [{"text": "q"}]}]
)
text = "".join(
    e["contentBlockDelta"]["delta"].get("text", "")
    for e in reply["stream"] if "contentBlockDelta" in e
)
with open(os.environ["AGENT_OUT"], "w") as handle:
    json.dump({"text": text}, handle)
"""

PIECES = ["<b>", " & é", " done"]


def _ollama_body(written: str, *, extra: bool = False) -> bytes:
    """``/api/chat`` NDJSON as a server writes it: *written* is how each line is encoded."""
    usage = {"total_duration": 5, "prompt_eval_count": 1, "eval_count": 2}
    lines = []
    for n, piece in enumerate([*PIECES, ""], start=1):
        done = n == len(PIECES) + 1
        chunk: dict[str, Any] = {
            "model": "m", "created_at": f"2026-01-01T00:00:0{n}Z",
            "message": {"role": "assistant", "content": piece},
        }
        if done:
            chunk.update({"done_reason": "stop", "done": True, **usage})
        else:
            chunk["done"] = False
        if extra and n == 1:
            chunk["logprobs"] = [{"token": "x", "logprob": -0.5}]
        if written == "spaced":
            line = json.dumps(chunk)
        else:
            line = json.dumps(chunk, separators=(",", ":"), ensure_ascii=False)
        if written == "go":
            for char in "<>&":
                line = line.replace(char, f"\\u{ord(char):04x}")
        lines.append(line + "\n")
    return "".join(lines).encode()


def _bedrock_body(written: str) -> bytes:
    events: list[tuple[str, dict[str, Any]]] = [("messageStart", {"role": "assistant"})]
    events += [("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": piece}})
               for piece in PIECES]
    events += [
        ("contentBlockStop", {"contentBlockIndex": 0}),
        ("messageStop", {"stopReason": "end_turn"}),
        ("metadata", {"usage": {"inputTokens": 1, "outputTokens": 2, "totalTokens": 3},
                      "metrics": {"latencyMs": 7}}),
    ]
    frames = []
    for event_type, payload in events:
        if written.startswith("padded"):
            payload = {**payload, "p": "abcdefgh"}
        if written == "padded-extra" and event_type == "contentBlockDelta":
            payload = {**payload, "q": 1}  # replay rebuilds deltas, without it
        separators = (", ", ": ") if written == "spaced" else (",", ":")
        frames.append(encode_message(
            [(":event-type", event_type), (":content-type", "application/json"),
             (":message-type", "event")],
            json.dumps(payload, separators=separators, ensure_ascii=False).encode(),
        ))
    return b"".join(frames)


class _BytesServer:
    def __init__(self) -> None:
        self.body = b""
        self.content_type = "application/x-ndjson"
        self.hits = 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 -- http.server API
                self.rfile.read(int(self.headers.get("content-length", 0)))
                owner.hits += 1
                self.send_response(200)
                self.send_header("content-type", owner.content_type)
                self.send_header("content-length", str(len(owner.body)))
                self.end_headers()
                self.wfile.write(owner.body)

            def log_message(self, *args: Any) -> None:
                pass

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


@pytest.fixture
def server() -> Iterator[_BytesServer]:
    srv = _BytesServer()
    yield srv
    srv.close()


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _BytesServer) -> dict[str, Path]:
    monkeypatch.setenv("AGENT_OUT", str(tmp_path / "out.json"))
    monkeypatch.setenv("OLLAMA_BASE_URL", server.url)
    monkeypatch.setenv("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", server.url)
    for var in ("AGENT_BODY", "FORCE_COLOR", "COLORTERM", "OLLAMA_HOST"):
        monkeypatch.delenv(var, raising=False)
    return {
        "agent": tmp_path / "agent.py", "out": tmp_path / "out.json",
        "body": tmp_path / "body.bin", "runs": tmp_path / "runs",
        "replays": tmp_path / "replays",
    }


def _capture(paths: dict[str, Path], agent: str) -> Path:
    paths["agent"].write_text(agent)
    result = runner.invoke(
        app, ["capture", "--output-dir", str(paths["runs"]), sys.executable, str(paths["agent"])]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in paths["runs"].iterdir() if (p / "capsule.yaml").exists()]
    return capsule


def _replay(paths: dict[str, Path], capsule: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    runner.invoke(app, ["replay", str(capsule), "-o", str(paths["replays"])])
    (replay_dir,) = list(paths["replays"].iterdir())
    result = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    checks = {c["name"]: c for c in result["fidelity"]["checks"]}
    assert "stream_bytes" in checks, result["fidelity"]
    return result["fidelity"], checks["stream_bytes"]


def _record(capsule: Path) -> dict[str, Any]:
    (line,) = (capsule / "model-calls.jsonl").read_text().splitlines()
    record: dict[str, Any] = json.loads(line)
    return record


#: The note says what the check covers, whatever its result.
SCOPE = "not the values in it"


def _payloads(body: bytes) -> list[dict[str, Any]]:
    return [json.loads(message.payload) for message in Decoder().feed(body)]


# ── Ollama ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("written", ["compact", "spaced", "go"])
def test_an_ollama_stream_is_served_byte_for_byte(
    paths: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _BytesServer, written: str
) -> None:
    server.body = _ollama_body(written)
    monkeypatch.setenv("AGENT_BODY", str(paths["body"]))
    capsule = _capture(paths, OLLAMA_AGENT)
    assert paths["body"].read_bytes() == server.body
    paths["body"].unlink()

    fidelity, check = _replay(paths, capsule)

    assert server.hits == 1, "the replay reached the server"
    assert paths["body"].read_bytes() == server.body
    assert check["equal"] is True, check
    assert SCOPE in check["note"], check
    assert "padding" not in check["note"], check
    assert fidelity["verdict"] == "faithful", fidelity


def test_an_ollama_line_replay_cannot_rebuild_is_not_compared(
    paths: dict[str, Path], server: _BytesServer
) -> None:
    server.body = _ollama_body("compact", extra=True)
    capsule = _capture(paths, OLLAMA_AGENT)

    fidelity, check = _replay(paths, capsule)

    assert server.hits == 1, "the replay reached the server"
    assert check["equal"] is None, check
    assert "byte for byte" in check["note"]
    assert SCOPE in check["note"], check
    assert fidelity["verdict"] == "not_compared", fidelity


def test_an_ollama_record_without_the_signature_is_not_compared(
    paths: dict[str, Path], server: _BytesServer
) -> None:
    server.body = _ollama_body("compact")
    capsule = _capture(paths, OLLAMA_AGENT)
    record = _record(capsule)
    del record["extensions"]["io.novafabric.stream_body"]
    (capsule / "model-calls.jsonl").write_text(json.dumps(record) + "\n")

    fidelity, check = _replay(paths, capsule)

    assert check["equal"] is None, check
    assert fidelity["verdict"] == "not_compared", fidelity


def test_the_body_signature_holds_no_content(
    paths: dict[str, Path], server: _BytesServer
) -> None:
    """Two streams that differ only in their text, at the same lengths, sign the same."""
    signatures = []
    for text in ("abc", "xyz"):
        server.body = _ollama_body("compact").replace(b" done", b" " + text.encode() + b"!")
        capsule = _capture(paths, OLLAMA_AGENT)
        signatures.append(_record(capsule)["extensions"]["io.novafabric.stream_body"])
        paths["runs"].rename(paths["runs"].with_name(f"runs-{text}"))
    assert signatures[0] == signatures[1]


# ── Bedrock ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("written", "equal"),
    [("compact", True), ("spaced", True), ("padded", True), ("padded-extra", None)],
)
def test_a_bedrock_stream_is_compared_apart_from_its_padding(
    paths: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _BytesServer,
    written: str, equal: bool | None,
) -> None:
    pytest.importorskip("boto3")
    from novafabric.replay._bedrock_serve import served_response

    monkeypatch.delenv("OLLAMA_BASE_URL")  # one server: it must read as Bedrock only

    server.body = _bedrock_body(written)
    server.content_type = "application/vnd.amazon.eventstream"
    capsule = _capture(paths, BEDROCK_AGENT)
    served = served_response("aws.bedrock.converse_stream", _record(capsule))
    if written in ("compact", "spaced"):
        assert served.body == server.body
    elif written == "padded":
        assert served.body != server.body
        assert _payloads(served.body) == [
            {k: v for k, v in payload.items() if k != "p"}
            for payload in _payloads(server.body)
        ]

    fidelity, check = _replay(paths, capsule)

    assert server.hits == 1, "the replay reached the server"
    assert check["equal"] is equal, check
    assert SCOPE in check["note"], check
    assert "padding" in check["note"], check
    assert fidelity["verdict"] == ("faithful" if equal else "not_compared"), fidelity
