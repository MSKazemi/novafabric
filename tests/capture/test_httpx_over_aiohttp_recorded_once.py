"""One call through httpx over an aiohttp transport is recorded once.

``openai.DefaultAioHttpClient`` (and any httpx client with an aiohttp-backed
transport, such as ``httpx_aiohttp``) sends each request through the httpx
client's ``send`` and then ``aiohttp.ClientSession._request``. Both hooks are
installed, so without layering the one logical call was recorded twice: two wire
model calls and two network events (ROADMAP "Next", the ``DefaultAioHttpClient``
row). The httpx hook claims the one request it sends
(``capture/hooks/_layering.claim_request``) and the aiohttp hook passes that
request through; httpx keeps the record.

The claim is narrow on purpose: any *other* aiohttp request made during the send
(an httpx event hook's own call, a task that outlives the send) is still recorded.

Everything here is real and local: an aiohttp server on 127.0.0.1, the real
hooks from ``install_all``, and the URL registry pointed at that server.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar

import aiohttp
import httpx
import pytest
from aiohttp import web

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import _layering

RUN_ID = "01HXLAYER00000000000000000"
REPLY = {
    "id": "chatcmpl-layer",
    "object": "chat.completion",
    "created": 0,
    "model": "gpt-layer",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
}
REQUEST = {"model": "gpt-layer", "messages": [{"role": "user", "content": "hello"}]}
T = TypeVar("T")


@pytest.fixture(autouse=True)
def _clean_global_hook_state() -> Iterator[None]:
    from novafabric.capture.event_recorder import set_current_recorder
    from novafabric.capture.hooks import uninstall_all

    uninstall_all()
    set_current_recorder(None)
    yield
    uninstall_all()
    set_current_recorder(None)


class AiohttpTransport(httpx.AsyncBaseTransport):
    """An httpx transport that sends through ``aiohttp.ClientSession``, as
    ``httpx_aiohttp.AiohttpTransport`` (behind ``openai.DefaultAioHttpClient``) does."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        async with aiohttp.ClientSession() as session:
            async with session.request(
                request.method,
                str(request.url),
                data=await request.aread(),
                headers={k: v for k, v in request.headers.items() if k.lower() != "host"},
            ) as resp:
                body = await resp.read()
                return httpx.Response(
                    resp.status,
                    headers={"content-type": resp.headers.get("content-type", "")},
                    content=body,
                    request=request,
                )


def _lines(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


async def _with_server(test: Callable[[str], Awaitable[T]]) -> T:
    async def completions(request: web.Request) -> web.Response:
        await request.read()
        return web.json_response(REPLY)

    app = web.Application()
    for path in ("/v1/chat/completions", "/v1/moderations", "/unregistered/v1/chat/completions"):
        app.router.add_post(path, completions)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    host, port = runner.addresses[0][:2]
    try:
        return await test(f"http://{host}:{port}")
    finally:
        await runner.cleanup()


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Real hooks recording into one capsule; the registry knows only 127.0.0.1."""
    registry = tmp_path / "url_registry.yaml"
    registry.write_text(
        "schema_version: '0.1.0'\n"
        "patterns:\n"
        "  - match: '^http://127\\.0\\.0\\.1:[0-9]+/v1/'\n"
        "    match_kind: regex\n"
        "    gen_ai_system: openai\n"
    )
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))
    from novafabric.capture.hooks import install_all

    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path / "capsules")
    writer.open()
    install_all(writer=writer, parent_span_id="0" * 16)
    return writer.capsule_dir


def _records(capsule: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return _lines(capsule / "model-calls.jsonl"), _lines(capsule / "network_events.jsonl")


def _event_libraries(capsule: Path) -> list[tuple[str, str]]:
    return sorted((e["library"], e["url"].rsplit("/", 1)[1]) for e in _records(capsule)[1])


async def _aiohttp_post(url: str) -> int:
    async with aiohttp.ClientSession() as session:
        async with session.post(url, json=REQUEST) as resp:
            await resp.read()
            return resp.status


def test_httpx_over_aiohttp_is_one_model_call_and_one_network_event(capsule: Path) -> None:
    async def run(base: str) -> httpx.Response:
        async with httpx.AsyncClient(transport=AiohttpTransport()) as client:
            return await client.post(f"{base}/v1/chat/completions", json=REQUEST)

    response = asyncio.run(_with_server(run))

    assert response.status_code == 200 and response.json() == REPLY
    calls, events = _records(capsule)
    assert len(calls) == 1, calls
    assert len(events) == 1, events
    assert events[0]["library"] == "httpx"
    assert events[0]["status_code"] == 200


def test_a_direct_aiohttp_call_is_still_recorded_once(capsule: Path) -> None:
    assert asyncio.run(_with_server(lambda b: _aiohttp_post(f"{b}/v1/chat/completions"))) == 200
    calls, events = _records(capsule)
    assert len(calls) == 1 and len(events) == 1
    assert events[0]["library"] == "aiohttp"


def test_the_claim_ends_with_the_httpx_call(capsule: Path) -> None:
    """A direct aiohttp call after an httpx-over-aiohttp call is recorded by aiohttp."""

    async def run(base: str) -> None:
        async with httpx.AsyncClient(transport=AiohttpTransport()) as client:
            await client.post(f"{base}/v1/chat/completions", json=REQUEST)
        await _aiohttp_post(f"{base}/v1/chat/completions")

    asyncio.run(_with_server(run))
    calls, events = _records(capsule)
    assert len(calls) == 2
    assert [e["library"] for e in events] == ["httpx", "aiohttp"]


def test_an_event_hooks_own_aiohttp_request_is_still_recorded(capsule: Path) -> None:
    """Review finding: a blanket guard over the whole send hid this request."""

    async def run(base: str) -> None:
        async def moderate(request: httpx.Request) -> None:
            await _aiohttp_post(f"{base}/v1/moderations")

        async with httpx.AsyncClient(
            transport=AiohttpTransport(), event_hooks={"request": [moderate]}
        ) as client:
            await client.post(f"{base}/v1/chat/completions", json=REQUEST)

    asyncio.run(_with_server(run))
    assert len(_records(capsule)[0]) == 2
    assert _event_libraries(capsule) == [("aiohttp", "moderations"), ("httpx", "completions")]


def test_a_task_that_outlives_the_send_is_still_recorded(capsule: Path) -> None:
    """Review finding: a task started inside the send copies its context; after
    the transport took the claim, the task's own request to the same URL counts."""

    async def run(base: str) -> None:
        started: list[asyncio.Task[int]] = []

        async def spawn(request: httpx.Request) -> None:
            async def later() -> int:
                await asyncio.sleep(0.2)
                return await _aiohttp_post(f"{base}/v1/chat/completions")

            started.append(asyncio.create_task(later()))

        async with httpx.AsyncClient(
            transport=AiohttpTransport(), event_hooks={"request": [spawn]}
        ) as client:
            await client.post(f"{base}/v1/chat/completions", json=REQUEST)
        assert await started[0] == 200

    asyncio.run(_with_server(run))
    calls, events = _records(capsule)
    assert len(calls) == 2
    assert [e["library"] for e in events] == ["httpx", "aiohttp"]


def test_a_failure_inside_aiohttp_is_recorded_once_by_httpx(capsule: Path) -> None:
    """The aiohttp request is refused (nothing listens), so aiohttp's own hook sees
    the failure inside the claim; httpx records the one attempt as an error."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]

    async def run() -> None:
        async with httpx.AsyncClient(transport=AiohttpTransport()) as client:
            await client.post(f"http://127.0.0.1:{closed_port}/v1/chat/completions", json=REQUEST)

    with pytest.raises(aiohttp.ClientConnectorError):
        asyncio.run(run())
    calls, events = _records(capsule)
    assert len(calls) == 1 and len(events) == 1
    assert calls[0]["status"] == "error"
    assert events[0]["library"] == "httpx"


def test_an_unregistered_url_is_recorded_by_neither_hook(capsule: Path) -> None:
    async def run(base: str) -> int:
        async with httpx.AsyncClient(transport=AiohttpTransport()) as client:
            response = await client.post(f"{base}/unregistered/v1/chat/completions", json=REQUEST)
            return response.status_code

    assert asyncio.run(_with_server(run)) == 200
    assert _records(capsule) == ([], [])


@pytest.mark.parametrize("stream", [False, True])
def test_openais_vendored_aiohttp_client_is_recorded_once(capsule: Path, stream: bool) -> None:
    """The real path behind ``openai.DefaultAioHttpClient``: httpx2 with the
    vendored ``httpx_aiohttp`` transport (``data=request.stream``, no redirects)."""
    vendored = pytest.importorskip("openai._vendor.httpx_aiohttp")

    async def run(base: str) -> bytes:
        async with vendored.Httpx2AiohttpClient() as client:
            url = f"{base}/v1/chat/completions"
            if not stream:
                return bytes((await client.post(url, json=REQUEST)).content)
            async with client.stream("POST", url, json=REQUEST) as response:
                return b"".join([chunk async for chunk in response.aiter_bytes()])

    assert json.loads(asyncio.run(_with_server(run))) == REPLY
    calls, events = _records(capsule)
    assert len(calls) == 1 and len(events) == 1
    assert events[0]["library"] == "httpx2"


@pytest.mark.parametrize(
    ("claimed", "seen", "taken"),
    [
        ("http://127.0.0.1:8080/v1/x", "http://127.0.0.1:8080/v1/x", True),
        ("HTTPS://API.example.com/v1/x", "https://api.example.com:443/v1/x", True),
        ("http://h.example/", "http://h.example", True),
        ("http://h.example/v1/x?a=1", "http://h.example/v1/x?a=2", False),
        ("http://h.example/v1/x", "http://h.example/v1/y", False),
        ("http://h.example:80/v1/x", "http://h.example:8080/v1/x", False),
        ("http://h.example:99999/v1/x", "http://h.example:99999/v1/x", False),  # unreadable
    ],
)
def test_a_request_claim_matches_one_url_once(claimed: str, seen: str, taken: bool) -> None:
    with _layering.claim_request(claimed):
        assert _layering.take_claimed_request(seen) is taken
        assert _layering.take_claimed_request(seen) is False  # at most once
    assert _layering.take_claimed_request(seen) is False  # and only inside the claim


def test_a_request_claim_leaves_the_requests_urllib3_guard_alone() -> None:
    """urllib3 still answers only to ``claim_higher_layer`` (requests over urllib3)."""
    with _layering.claim_request("http://h.example/v1/x"):
        assert _layering.is_inside_higher_layer() is False


def test_an_untaken_claim_ends_with_its_context() -> None:
    with _layering.claim_request("http://h.example/v1/x"):
        pass
    assert _layering.take_claimed_request("http://h.example/v1/x") is False


def test_a_plain_httpx_call_then_aiohttp_to_the_same_url_are_both_recorded(capsule: Path) -> None:
    """httpx's own transport never takes the claim; it must not outlive the send."""

    async def run(base: str) -> None:
        async with httpx.AsyncClient() as client:
            await client.post(f"{base}/v1/chat/completions", json=REQUEST)
        await _aiohttp_post(f"{base}/v1/chat/completions")

    asyncio.run(_with_server(run))
    calls, events = _records(capsule)
    assert len(calls) == 2
    assert [e["library"] for e in events] == ["httpx", "aiohttp"]


def test_a_redirect_httpx_follows_records_the_next_hop_through_aiohttp(capsule: Path) -> None:
    """Known limit, pinned: the claim names the URL httpx sends first. When httpx
    follows a redirect (the vendored transport passes ``allow_redirects=False``),
    the next hop goes to another URL and the aiohttp hook records it. Before the
    claim, aiohttp recorded every hop as well (3 model calls here, now 2)."""
    vendored = pytest.importorskip("openai._vendor.httpx_aiohttp")

    async def with_redirect(base: str) -> int:
        async with vendored.Httpx2AiohttpClient(follow_redirects=True) as client:
            response = await client.post(f"{base}/v1/moved", json=REQUEST)
            return int(response.status_code)

    async def serve(test: Callable[[str], Awaitable[int]]) -> int:
        async def moved(request: web.Request) -> web.Response:
            await request.read()
            raise web.HTTPTemporaryRedirect("/v1/chat/completions")

        async def completions(request: web.Request) -> web.Response:
            await request.read()
            return web.json_response(REPLY)

        app = web.Application()
        app.router.add_post("/v1/moved", moved)
        app.router.add_post("/v1/chat/completions", completions)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        host, port = runner.addresses[0][:2]
        try:
            return await test(f"http://{host}:{port}")
        finally:
            await runner.cleanup()

    assert asyncio.run(serve(with_redirect)) == 200
    assert len(_records(capsule)[0]) == 2
    assert _event_libraries(capsule) == [("aiohttp", "completions"), ("httpx2", "moved")]
