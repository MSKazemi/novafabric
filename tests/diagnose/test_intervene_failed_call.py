"""``nova diagnose --intervene`` on a model call that was recorded as failed.

Clearing the call's error leaves neither a reply nor an error to serve, so the
substitution never reaches the re-run. The result has to say that. Loopback only.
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


class _BadRequest(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(_BODY)))
        self.end_headers()
        self.wfile.write(_BODY)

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
