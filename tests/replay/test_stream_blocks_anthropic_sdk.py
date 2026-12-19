"""The Anthropic SDK end to end: a block replay does not serve is not compared.

Kept out of ``tests/replay/fidelity``: the golden job runs that directory and does not
install ``anthropic``. The same streams are checked there without the SDK. The SDK is a
development dependency, so here it is imported outright: a test run without it fails
rather than skips.
"""

from __future__ import annotations

import json
from pathlib import Path

import anthropic  # noqa: F401 - missing means a failed run, not a skipped case
import pytest

pytest.importorskip("openai")

from replay.fidelity.test_fidelity_stream_chunks import (  # noqa: E402
    MESSAGES_AGENT,
    _messages_events,
)
from replay.test_stream_fragments_replay import (  # noqa: E402
    TEXT,
    _capture,
    _replay,
    _Server,
    env,
    server,
)

__all__ = ["env", "server"]

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]


@pytest.mark.parametrize(
    ("opted_in", "extra", "verdict"),
    [(False, "none", "faithful"), (False, "thinking", "not_compared"),
     (False, "redacted_thinking", "not_compared"), (False, "citation", "not_compared"),
     (True, "thinking", "faithful"), (True, "redacted_thinking", "faithful"),
     (True, "citation", "not_compared")],
)
def test_the_verdict_says_whether_each_block_was_served_as_it_arrived(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server,
    opted_in: bool, extra: str, verdict: str,
) -> None:
    monkeypatch.delenv("NOVAFABRIC_CAPTURE_REPLY_BLOCKS", raising=False)
    if opted_in:
        monkeypatch.setenv("NOVAFABRIC_CAPTURE_REPLY_BLOCKS", "1")
    env["agent"].write_text(MESSAGES_AGENT)
    server.events = _messages_events(extra)
    capsule = _capture(env, monkeypatch, "messages")
    assert json.loads(env["out"].read_text()) == {"text": "".join(TEXT)}

    fidelity, check = _replay(env, capsule)

    assert server.hits == 1, "the replay reached the server"
    assert check["equal"] is (True if verdict == "faithful" else None), check
    assert fidelity["verdict"] == verdict, fidelity
