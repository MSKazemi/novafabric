"""The 20000-fragment limit, through the CLI (``PREREGISTRATION-stream-followups.md``, part C).

A stream of exactly the limit is compared; one fragment more is not, and says so.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("openai")

from novafabric.cli.main import app  # noqa: E402
from replay.fidelity._cli_runner import runner  # noqa: E402
from replay.test_stream_fragments_replay import (  # noqa: E402
    _capture,
    _result,
    _Server,
    env,
    server,
)

__all__ = ["env", "server"]

pytestmark = [pytest.mark.timeout(600), pytest.mark.xdist_group("replay-fidelity")]

#: The limit capture documents, written here as a number on purpose.
LIMIT = 20_000

AGENT = """
import json, os
import openai

client = openai.OpenAI(
    api_key="sk-test-not-a-key", base_url=os.environ["AGENT_URL"], max_retries=0
)
messages = [{"role": "user", "content": "q"}]
text = []
for chunk in client.chat.completions.create(model="m", messages=messages, stream=True):
    text += [c.delta.content for c in chunk.choices if c.delta.content]
# The text only, never how it arrived: the verdict on the cuts rests on ``stream_bytes``.
with open(os.environ["AGENT_OUT"], "w") as handle:
    json.dump({"text": "".join(text)}, handle)
"""


def _events(strings: int) -> list[dict[str, Any]]:
    """*strings* content strings, the first in the role chunk, then the finish chunk."""
    base = {"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": "m"}
    deltas: list[dict[str, Any]] = [{"role": "assistant", "content": ""}]
    deltas += [{"content": "a"}] * (strings - 1)
    events = [{**base, "choices": [{"index": 0, "delta": d, "finish_reason": None}]}
              for d in deltas]
    events.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
    return events


@pytest.mark.parametrize(
    ("strings", "verdict", "exit_code"),
    [(LIMIT, "faithful", 0), (LIMIT + 1, "not_compared", 4)],
    ids=["at-the-limit", "one-past"],
)
def test_a_stream_past_the_fragment_limit_is_not_compared(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server,
    strings: int, verdict: str, exit_code: int,
) -> None:
    env["agent"].write_text(AGENT)
    server.events = _events(strings)
    capsule = _capture(env, monkeypatch, "chat")

    # The flag only reads the finished result (``cli/replay.py``), so one replay shows both.
    result = runner.invoke(
        app, ["replay", str(capsule), "-o", str(env["replays"]), "--require-faithful"]
    )
    assert result.exit_code == exit_code, result.output

    fidelity, check = _result(env)
    assert server.hits == 1, "the replay reached the server"
    assert fidelity["verdict"] == verdict, fidelity
    assert check["equal"] is (True if verdict == "faithful" else None), check
    if verdict == "not_compared":
        assert f"more than {LIMIT} fragments" in check["note"]
