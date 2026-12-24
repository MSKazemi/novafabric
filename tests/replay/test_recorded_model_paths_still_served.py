"""A recorded call on a model path that replay refuses when unrecorded is still served.

Ollama ``/api/chat`` / ``/api/generate``, AWS Bedrock ``converse`` / ``invoke`` and Cohere
``/v2/chat`` are refused when the capsule holds no answer for them
(``test_live_model_calls_refused``). The refusal is judged only after every serving seam
passed the request on, so one the capsule does hold is answered from it.

The oracle is the server's own request log: it runs in the test process, on the same URL
at capture and at replay, so a served call is one that never reaches it.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("httpx")
pytest.importorskip("boto3")

runner = CliRunner()

AGENT = r'''
import json, os

import boto3
import httpx

BASE = os.environ["LM_BASE"]
ASK = [{"role": "user", "content": "q"}]
out = []

for path, body in (
    ("/api/chat", {"model": "m", "messages": ASK, "stream": False}),
    ("/api/generate", {"model": "m", "prompt": "q", "stream": False}),
    ("/cohere/v2/chat", {"model": "m", "messages": ASK}),
    ("/model/m/invoke", {"prompt": "q"}),  # boto3's own InvokeModel is not served at all
):
    out.append(httpx.post(BASE + path, json=body, timeout=30).json())

bedrock = boto3.client(
    "bedrock-runtime", region_name="eu-central-1", endpoint_url=BASE,
    aws_access_key_id="AKIDTESTONLY", aws_secret_access_key="not-a-real-secret",
)
out.append(bedrock.converse(
    modelId="m", messages=[{"role": "user", "content": [{"text": "q"}]}])["output"])

with open(os.environ["LM_OUT"], "w") as fh:
    json.dump(out, fh)
'''

#: Which provider each path of the test server stands in for.
REGISTRY = r"""schema_version: "0.1.0"
patterns:
  - match: '^http://127\.0\.0\.1:[0-9]+/api/'
    match_kind: regex
    gen_ai_system: ollama
  - match: '^http://127\.0\.0\.1:[0-9]+/cohere/'
    match_kind: regex
    gen_ai_system: cohere
  - match: '^http://127\.0\.0\.1:[0-9]+/model/'
    match_kind: regex
    gen_ai_system: aws.bedrock
"""


def _answer(path: str) -> dict[str, Any]:
    ollama = {"model": "m", "created_at": "2026-01-01T00:00:00Z", "done": True,
              "done_reason": "stop", "prompt_eval_count": 1, "eval_count": 1}
    if path == "/api/chat":
        return {**ollama, "message": {"role": "assistant", "content": "recorded chat"}}
    if path == "/api/generate":
        return {**ollama, "response": "recorded generate"}
    if path.endswith("/converse"):
        return {"output": {"message": {"role": "assistant",
                                       "content": [{"text": "recorded converse"}]}},
                "stopReason": "end_turn",
                "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                "metrics": {"latencyMs": 1}}
    return {"text": f"recorded {path}"}


@pytest.fixture
def server() -> Iterator[tuple[str, list[str]]]:
    posts: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            self.rfile.read(int(self.headers.get("content-length", 0)))
            path = unquote(self.path)
            posts.append(path)
            data = json.dumps(_answer(path)).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}", posts
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_recorded_ollama_cohere_and_bedrock_calls_are_served_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: tuple[str, list[str]]
) -> None:
    base, posts = server
    (tmp_path / "agent.py").write_text(AGENT, encoding="utf-8")
    (tmp_path / "url_registry.yaml").write_text(REGISTRY, encoding="utf-8")
    for var in (
        "FORCE_COLOR", "COLORTERM", "OLLAMA_HOST", "OLLAMA_BASE_URL", "AWS_PROFILE",
        "AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_BEDROCK", "AWS_ENDPOINT_URL_BEDROCK_RUNTIME",
        "AWS_SESSION_TOKEN", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy",
        "https_proxy", "all_proxy", "NOVAFABRIC_CAPTURE_WIRE_RESPONSES", "NOVA_CAPTURE_LEVEL",
    ):
        monkeypatch.delenv(var, raising=False)
    for name, value in {
        "NO_PROXY": "127.0.0.1", "LM_BASE": base, "LM_OUT": str(tmp_path / "out.json"),
        "NOVAFABRIC_URL_REGISTRY": str(tmp_path / "url_registry.yaml"),
        "AWS_CONFIG_FILE": str(tmp_path / "no-aws-config"),
        "AWS_SHARED_CREDENTIALS_FILE": str(tmp_path / "no-aws-credentials"),
        "AWS_EC2_METADATA_DISABLED": "true",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(tmp_path)

    captured_run = runner.invoke(app, [
        "capture", "--output-dir", str(tmp_path / "runs"), sys.executable,
        str(tmp_path / "agent.py"),
    ])
    assert captured_run.exit_code == 0, captured_run.output
    expected_posts = [
        "/api/chat", "/api/generate", "/cohere/v2/chat", "/model/m/invoke",
        "/model/m/converse",
    ]
    assert posts == expected_posts
    captured = json.loads((tmp_path / "out.json").read_text())
    (tmp_path / "out.json").unlink()
    posts.clear()
    (capsule,) = [p for p in (tmp_path / "runs").iterdir() if (p / "capsule.yaml").exists()]

    result = runner.invoke(app, ["replay", str(capsule), "-o", str(tmp_path / "replays")])

    (replay_dir,) = list((tmp_path / "replays").iterdir())
    doc = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    assert posts == [], "a recorded call was sent instead of served"
    assert result.exit_code == 0, (result.output, doc)
    assert json.loads((tmp_path / "out.json").read_text()) == captured
    contract = doc["replay_contract"]
    assert doc["model_calls_mocked"] == len(expected_posts)
    assert contract["model_calls_live"] == 0
    assert not contract.get("divergences")
