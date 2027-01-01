"""The aiohttp hook records the request that was sent, not what the workload made of it.

A streamed call is recorded when the workload's read of the response ends. A chat loop
appends the reply to the very list it sent, so a record built from the live containers
showed a request that already held its own answer.
"""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from capture.test_httpx_over_aiohttp_recorded_once import (  # noqa: F401 -- fixtures
    _clean_global_hook_state,
    _lines,
    capsule,
)

PAYLOAD: dict[str, Any] = {
    "model": "gpt-stream",
    "stream": True,
    "messages": [{"role": "user", "content": "hello"}],
}


async def _post_and_extend_the_history(payload: dict[str, Any]) -> None:
    async def completions(request: web.Request) -> web.StreamResponse:
        await request.read()
        response = web.StreamResponse()
        await response.prepare(request)
        await response.write(b"data: one\n\n")
        await asyncio.sleep(0.05)
        await response.write(b"data: [DONE]\n\n")
        return response

    app = web.Application()
    app.router.add_post("/v1/chat/completions", completions)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    host, port = runner.addresses[0][:2]
    try:
        async with aiohttp.ClientSession() as session:
            url = f"http://{host}:{port}/v1/chat/completions"
            async with session.post(url, json=payload) as response:
                await response.content.readline()
                payload["messages"][0]["content"] = "trimmed"
                payload["messages"].append({"role": "assistant", "content": "one"})
                await response.content.read()
    finally:
        await runner.cleanup()


@pytest.mark.parametrize("level", ["standard", "forensic"])
def test_a_history_changed_while_the_reply_streams_is_not_recorded(
    level: str, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    capsule_dir: Path = request.getfixturevalue("capsule")
    payload = copy.deepcopy(PAYLOAD)

    asyncio.run(_post_and_extend_the_history(payload))

    (record,) = _lines(capsule_dir / "model-calls.jsonl")
    assert record["gen_ai.request.messages"] == PAYLOAD["messages"]
