"""A replay of a capsule whose tool content was withheld is refused before anything runs.

A run's content policy (internal, experimental; no entry point selects it yet)
stores a tool call without its arguments, result, envelopes or error text. The
capsule here is captured with ``nova capture`` and its records are then replaced
by what a minimized run would have written. There is nothing to answer a call
with and nothing to compare with, so no mode runs the command: the tool's server
sees only the capture.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from capture import _tool_surfaces as surfaces
from typer.testing import CliRunner

from novafabric.capture import _tool_codec as codec
from novafabric.capture._content_policy import RunContentPolicy, resolve_run_content_policy
from novafabric.capture._content_projection import apply_content_policy
from novafabric.capture._tool_content_projection import apply_tool_content_policy
from novafabric.capture.content_digest import load_or_create_digest_key
from novafabric.capture.hooks import uninstall_all
from novafabric.cli.main import app
from novafabric.replay import _servability
from novafabric.replay._contract import is_servable_tool_record, not_servable_reason
from novafabric.replay._dispatcher import MockToolDispatcher
from novafabric.replay._errors import ReplayToolRecordNotServableError

runner = CliRunner()

AGENT = """
import os
import urllib.request

from novafabric.capture import record


@record.tool
def lookup(query: str) -> str:
    urllib.request.urlopen(os.environ["TOOL_URL"], timeout=10).read()
    return "the answer"


lookup("the question")
with open(os.environ["AGENT_OUT"], "a") as handle:
    handle.write("ran\\n")
"""


@dataclass
class _Server:
    url: str = ""
    hits: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


@pytest.fixture
def server() -> Iterator[_Server]:
    seen = _Server()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 -- http.server API
            with seen.lock:
                seen.hits += 1
            self.send_response(200)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args: Any) -> None:
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    seen.url = f"http://127.0.0.1:{http.server_address[1]}/tool"
    yield seen
    http.shutdown()
    http.server_close()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: _Server) -> dict[str, Path]:
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT)
    paths = {
        "agent": agent, "out": tmp_path / "out.txt",
        "runs": tmp_path / "runs", "replays": tmp_path / "replays",
    }
    monkeypatch.setenv("AGENT_OUT", str(paths["out"]))
    monkeypatch.setenv("TOOL_URL", server.url)
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    for var in ("FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(var, raising=False)
    return paths


@pytest.fixture
def policy(tmp_path: Path) -> RunContentPolicy:
    load_or_create_digest_key(tmp_path / "keyhome")
    return resolve_run_content_policy(preview=True, level="standard", key_dir=tmp_path / "keyhome")


def _capture(env: dict[str, Path]) -> Path:
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    return capsule


def _records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _write(path: Path, records: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def _mcp_records(tmp_path: Path, policy: RunContentPolicy | None) -> list[dict[str, Any]]:
    uninstall_all()
    capsule = surfaces.mcp_hook(tmp_path / "mcp", surfaces.writers(policy))
    return surfaces.tool_records(capsule)


def _model_record(policy: RunContentPolicy) -> dict[str, Any]:
    """A failed model call: withheld, it would otherwise be served as its recorded error."""
    record = {
        "schema_version": "0.1.0", "model_call_id": "01HXTEST000000000000000001",
        "parent_span_id": "aabbccddeeff0011", "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:01Z", "duration_ms": 1, "status": "error",
        "gen_ai.system": "openai", "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "m", "gen_ai.response.model": "m",
        "gen_ai.request.messages": [{"role": "user", "content": "q"}],
        "gen_ai.response.choices": [],
        "gen_ai.usage.input_tokens": 0, "gen_ai.usage.output_tokens": 0,
        "error": {"type": "BadRequestError", "message": "no", "traceback_ref": None},
    }
    return apply_content_policy(record, policy)[0]


def _withhold(capsule: Path, kind: str, policy: RunContentPolicy, tmp_path: Path) -> None:
    calls = capsule / "tool-calls.jsonl"
    (recorded,) = _records(calls)
    assert recorded["arguments"] == {"query": "the question"}
    if kind == "python":
        _write(calls, [apply_tool_content_policy(recorded, policy)[0]])
    elif kind == "mcp":
        _write(calls, _mcp_records(tmp_path, policy))
    else:
        _write(capsule / "model-calls.jsonl", [_model_record(policy)])


def _intervention(tmp_path: Path) -> list[str]:
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.safe_dump({
        "target": {"stream": "tool-calls", "event_index": 0},
        "replace_tool_result": {"value": "another answer"},
    }))
    return ["--mode", "intervention", "--intervention-file", str(spec)]


def _result(directory: Path) -> dict[str, Any]:
    (replay_dir,) = list(directory.iterdir())
    result: dict[str, Any] = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    return result


MODES = {
    "strict": [],
    "permissive": ["--permissive"],
    "permissive-and-ladder": ["--permissive", "--allow-unknown-mutation"],
    "dry-run": ["--dry-run"],
    "dry-run-permissive": ["--dry-run", "--permissive"],
    "intervention": None,
    "intervention-dry-run": None,
}


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ["python", "mcp", "model"])
def test_every_mode_refuses_and_nothing_runs(
    env: dict[str, Path], server: _Server, policy: RunContentPolicy, tmp_path: Path,
    kind: str, mode: str,
) -> None:
    capsule = _capture(env)
    _withhold(capsule, kind, policy, tmp_path)
    flags = MODES[mode]
    if flags is None:
        flags = _intervention(tmp_path) + (["--dry-run"] if mode.endswith("dry-run") else [])

    result = runner.invoke(app, ["replay", str(capsule), "-o", str(env["replays"]), *flags])

    assert result.exit_code == 1, result.output
    assert server.hits == 1, f"the replay reached the tool's server: {result.output}"
    assert env["out"].read_text() == "ran\n", "the command ran again"
    doc = _result(env["replays"])
    assert doc["error"]["type"] == "ReplayContentWithheld", doc["error"]
    assert doc["status"] == ("dry_run" if "dry-run" in mode else "aborted")
    assert (doc.get("fidelity") or {}).get("verdict") != "faithful"
    what = "1 model call(s)" if kind == "model" else "tool call(s)"
    assert what in doc["error"]["message"]
    assert "--permissive does not lift this" in doc["error"]["message"]


@pytest.mark.parametrize("flags", [[], ["--permissive"]], ids=["strict", "permissive"])
def test_the_same_capsule_with_its_content_is_served(
    env: dict[str, Path], server: _Server, flags: list[str]
) -> None:
    """The control: the command does run, and the tool is answered from the capsule."""
    capsule = _capture(env)

    result = runner.invoke(app, ["replay", str(capsule), "-o", str(env["replays"]), *flags])

    assert result.exit_code == 0, result.output
    assert env["out"].read_text() == "ran\nran\n"
    assert server.hits == 1


def test_a_withheld_record_is_not_servable_on_any_surface(
    env: dict[str, Path], policy: RunContentPolicy, tmp_path: Path
) -> None:
    stored = _mcp_records(tmp_path / "stored", None)
    withheld = _mcp_records(tmp_path / "withheld", policy)

    assert not_servable_reason(stored[0]) is None
    for record in withheld:
        assert not_servable_reason(record) == codec.WITHHELD_TOOL_REASON
        assert not is_servable_tool_record(record)


@pytest.mark.parametrize("divergence_policy", ["fail", "warn"])
def test_the_dispatcher_neither_serves_nor_runs_a_withheld_mcp_call(
    policy: RunContentPolicy, tmp_path: Path, divergence_policy: str
) -> None:
    """Behind the engine's refusal: a matched withheld record is refused, never answered
    with the empty result its missing content would otherwise become."""
    record = _mcp_records(tmp_path, policy)[0]
    live: list[str] = []

    async def original(*_: Any) -> Any:
        live.append("ran")

    dispatcher = MockToolDispatcher(
        [record], divergence_policy=divergence_policy,
        permitted_mutation_classes=frozenset({"unknown"}),
    )
    with pytest.raises(ReplayToolRecordNotServableError):
        asyncio.run(dispatcher._call(original, None, record["tool_name"], {}, (), {}))

    assert live == []


def test_a_withheld_failed_model_call_is_counted(policy: RunContentPolicy) -> None:
    records = [_model_record(policy)]

    assert _servability.count_withheld_calls(records) == 1
