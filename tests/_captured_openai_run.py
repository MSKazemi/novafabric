"""A real captured run: a child process calls a loopback OpenAI-shaped provider."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from _loopback_provider import LoopbackProvider

from novafabric.capture.orchestrator import CaptureOrchestrator

MODEL = "example-model"
USAGE = {
    "prompt_tokens": 11,
    "completion_tokens": 3,
    "total_tokens": 14,
    "prompt_tokens_details": {"cached_tokens": 4},
}

_AGENT = """
import sys
import openai

base_url, calls, fail = sys.argv[1], int(sys.argv[2]), sys.argv[3] == "fail"
client = openai.OpenAI(base_url=base_url, api_key="unused", max_retries=0)
for _ in range(calls):
    client.chat.completions.create(
        model="example-model", messages=[{"role": "user", "content": "PROMPT-TEXT"}]
    )
if fail:
    raise RuntimeError("ERROR-TEXT")
"""


def capture_run(
    base: Path, usages: list[dict[str, Any] | None], *, fail: bool = False
) -> Path:
    """Capture an agent making one call per entry of *usages*; None: no usage in the reply."""
    base.mkdir(parents=True)
    agent = base / "agent.py"
    agent.write_text(_AGENT, encoding="utf-8")
    replies = []
    for usage in usages:
        body: dict[str, Any] = {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": MODEL,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "ANSWER-TEXT"},
                    "finish_reason": "stop",
                }
            ],
        }
        if usage is not None:
            body["usage"] = usage
        replies.append({"response": {"status": 200, "body": body}})
    with LoopbackProvider() as provider:
        provider.queue(replies)
        result = CaptureOrchestrator(base_dir=base / "runs").run(
            command=[
                sys.executable,
                str(agent),
                f"{provider.base_url}/v1",
                str(len(usages)),
                "fail" if fail else "ok",
            ]
        )
        assert len(provider.requests) == len(usages)
    return Path(result.capsule_dir)
