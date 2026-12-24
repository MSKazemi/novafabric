"""A call that streams where the record did not is a divergence, and the reverse.

Registered in ``PREREGISTRATION-stream-followups.md``, part D.
"""

from __future__ import annotations

import json
import shutil
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.cli.main import app
from replay.fidelity._cli_runner import runner

pytest.importorskip("openai")

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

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


class _Recording:
    """One capture of the agent, and each replay asked of it, run once."""

    def __init__(self, root: Path, streamed: str) -> None:
        root.mkdir()
        self.root, self.streamed, self.server = root, streamed, _Server()
        self.agent, self.out = root / "agent.py", root / "out.json"
        self.agent.write_text(AGENT)
        with self._env(streamed):
            result = runner.invoke(
                app,
                ["capture", "--output-dir", str(root / "runs"), sys.executable, str(self.agent)],
            )
        assert result.exit_code == 0, result.output
        (self.capsule,) = [p for p in (root / "runs").iterdir() if (p / "capsule.yaml").exists()]
        self._output = self.out.read_bytes()
        self._results: dict[tuple[Path, str, bool], dict[str, Any]] = {}

    @contextmanager
    def _env(self, stream: str) -> Iterator[None]:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("AGENT_OUT", str(self.out))
            patch.setenv("AGENT_URL", self.server.url)
            patch.setenv("AGENT_STREAM", stream)
            for var in ("FORCE_COLOR", "COLORTERM"):
                patch.delenv(var, raising=False)
            yield

    def replay(
        self, stream: str, *, permissive: bool = False, capsule: Path | None = None
    ) -> dict[str, Any]:
        capsule = capsule or self.capsule
        key = (capsule, stream, permissive)
        if key not in self._results:
            replays = self.root / f"replays-{len(self._results)}"
            self.out.write_bytes(self._output)  # as the capture left it, for every replay
            args = ["replay", str(capsule), "-o", str(replays)]
            with self._env(stream):
                runner.invoke(app, args + (["--permissive"] if permissive else []))
            (replay_dir,) = list(replays.iterdir())
            self._results[key] = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
        return self._results[key]


@pytest.fixture(scope="module")
def recorded(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[Callable[[str], _Recording]]:
    """The recording of the agent that streams (``"1"``) or does not (``"0"``), made once."""
    root, made = tmp_path_factory.mktemp("stream-mismatch"), dict[str, _Recording]()

    def get(streamed: str) -> _Recording:
        if streamed not in made:
            made[streamed] = _Recording(root / f"stream-{streamed}", streamed)
        return made[streamed]

    yield get
    for recording in made.values():
        recording.server.close()


@pytest.mark.parametrize("permissive", [False, True], ids=["strict", "permissive"])
@pytest.mark.parametrize(
    ("captured", "replayed"), [("0", "1"), ("1", "0"), ("0", "0"), ("1", "1")],
    ids=["streams-now", "stopped-streaming", "control-plain", "control-streamed"],
)
def test_a_stream_the_record_does_not_match_is_a_divergence(
    recorded: Callable[[str], _Recording], captured: str, replayed: str, permissive: bool,
) -> None:
    recording = recorded(captured)
    replay = recording.replay(replayed, permissive=permissive)

    kinds = [d["kind"] for d in replay["replay_contract"]["divergences"]]
    # One request, the capture's own: no replay of this recording added another.
    assert recording.server.hits == 1, "the replay reached the server"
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
    tmp_path: Path, recorded: Callable[[str], _Recording], marked: bool
) -> None:
    recording = recorded("0")
    capsule = recording.capsule
    (record,) = [
        json.loads(line) for line in (capsule / "model-calls.jsonl").read_text().splitlines()
    ]
    assert record["extensions"]["io.novafabric.streamed"] is False
    if not marked:  # as capture wrote it before it said so
        capsule = tmp_path / "runs" / recording.capsule.name
        shutil.copytree(recording.capsule, capsule)
        del record["extensions"]["io.novafabric.streamed"]
        (capsule / "model-calls.jsonl").write_text(json.dumps(record) + "\n")

    replay = recording.replay("1", capsule=capsule)

    kinds = [d["kind"] for d in replay["replay_contract"]["divergences"]]
    checks = {c["name"]: c for c in replay["fidelity"]["checks"]}
    assert recording.server.hits == 1, "the replay reached the server"
    if marked:
        assert kinds == ["stream_mismatch", "model_calls_unconsumed"]
        assert replay["fidelity"]["verdict"] == "diverged", replay["fidelity"]
    else:
        assert kinds == [], replay["replay_contract"]
        assert checks["stream_bytes"]["equal"] is None, checks["stream_bytes"]
        assert replay["fidelity"]["verdict"] == "not_compared", replay["fidelity"]
