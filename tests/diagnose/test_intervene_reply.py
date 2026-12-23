"""A reply for ``nova diagnose --intervene``: every verdict, on a real capture.

The captured call fails with HTTP 400, so clearing its error alone leaves replay
nothing to serve. Loopback only.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_OK = json.dumps({
    "id": "c", "object": "chat.completion", "created": 0, "model": "m",
    "choices": [{"index": 0, "finish_reason": "stop",
                 "message": {"role": "assistant", "content": "RECORDED"}}],
}).encode()


class _Handler(BaseHTTPRequestHandler):
    """``/ok/`` paths answer 200, every other path 400."""

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        status, body = (200, _OK) if "/ok/" in self.path else (400, b'{"error":{}}')
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def base_url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def _capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str) -> str:
    """Capture an agent that succeeds only when the model answers ``RECORDED``."""
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    (work / "agent.py").write_text(
        "from openai import OpenAI\n"
        f"client = OpenAI(base_url={url!r}, api_key='k', max_retries=0)\n"
        "reply = client.chat.completions.create(\n"
        "    model='m', messages=[{'role': 'user', 'content': 'hi'}])\n"
        "raise SystemExit(reply.choices[0].message.content != 'RECORDED')\n"
    )
    monkeypatch.chdir(work)
    capsules = tmp_path / "capsules"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsules))
    before = set(capsules.glob("*"))
    runner.invoke(app, ["capture", "--", sys.executable, "agent.py"])
    (new,) = set(capsules.glob("*")) - before
    return new.name


def _diagnose(tmp_path: Path, run_id: str, *extra: str) -> dict[str, object]:
    result = runner.invoke(
        app,
        ["diagnose", run_id, "--capsule-dir", str(tmp_path / "capsules"), "--intervene",
         "--replay-dir", str(tmp_path / "replays"), "--output", "json", *extra],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout[result.stdout.index("{"):])
    return dict(payload["verification"])


def test_each_verdict_is_reached_and_names_the_reply_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    pytest.importorskip("openai")
    failed = _capture(tmp_path, monkeypatch, f"{base_url}/v1")
    good = _capture(tmp_path, monkeypatch, f"{base_url}/ok/v1")

    bare = _diagnose(tmp_path, failed)
    assert bare["verdict"] == "INCONCLUSIVE", bare
    assert "no verdict is possible" in str(bare["reason"])
    assert bare["reply_source"] is None

    typed = _diagnose(tmp_path, failed, "--reply", "RECORDED")
    assert typed["verdict"] == "CONFIRMED", typed
    assert typed["reply_source"] == {"origin": "user"}
    assert "RECORDED" not in json.dumps(typed["intervention"])

    wrong = _diagnose(tmp_path, failed, "--reply", "something else")
    assert wrong["verdict"] == "REFUTED", wrong
    assert "user supplied" in str(wrong["reason"])

    recorded = _diagnose(tmp_path, failed, "--reply-from", good)
    assert recorded["verdict"] == "CONFIRMED", recorded
    source = recorded["reply_source"]
    assert isinstance(source, dict)
    assert (source["origin"], source["run_id"], source["call_index"]) == (
        "recorded_call", good, 0)

    text = runner.invoke(
        app,
        ["diagnose", failed, "--capsule-dir", str(tmp_path / "capsules"), "--intervene",
         "--replay-dir", str(tmp_path / "replays")],
    )
    assert text.output.index("No reply supplied") < text.output.index("Verdict:")


@pytest.mark.parametrize(("extra", "message"), [
    (["--intervene", "--reply-from", "no-such-run"], "no capsule for run id"),
    (["--intervene", "--reply-from", "../x"], "is not a run id"),
    (["--intervene", "--reply-from", "{run}"], "0 successful calls"),
    (["--intervene", "--reply-from", "{run}:0"], "not a successful call"),
    (["--intervene", "--reply", "a", "--reply-from", "b"], "not both"),
    (["--reply", "a"], "only apply with --intervene"),
])
def test_a_reply_that_cannot_be_used_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str,
    extra: list[str], message: str,
) -> None:
    pytest.importorskip("openai")
    failed = _capture(tmp_path, monkeypatch, f"{base_url}/v1")

    result = runner.invoke(
        app,
        ["diagnose", failed, "--capsule-dir", str(tmp_path / "capsules"),
         *[a.format(run=failed) for a in extra]],
    )

    assert result.exit_code == 1, result.output
    assert message in " ".join(result.output.split())
    assert not (tmp_path / "replays").exists()
