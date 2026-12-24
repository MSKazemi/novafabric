"""An MCP tool-call record names the tool definition the server had offered.

MCP gives a tool no version, so a server that changes a tool's description or
schema under the same name left no trace. The record now has a digest of the
definition last offered before the call, from the hook and from both proxies.
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import jsonschema
import pytest
from pydantic import BaseModel, ConfigDict, Field

from novafabric.capture import _mcp_offer
from novafabric.capture._mcp_offer import ToolOffers
from novafabric.capture._tool_codec import MCP_TOOL_DEFINITION_EXT
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._mcp import MCPHook
from novafabric.proxy import _bounded
from novafabric.proxy.mcp_proxy import MCPHttpProxy, MCPProxy

RUN_ID = "01HXTEST000000000000000000"
SPAN = "aabbccddeeff0011"
SCHEMA = json.loads(
    (Path(__file__).parents[1] / "src/novafabric/schemas/tool-call.schema.json").read_text()
)
TEXT = "Reads one zebra-coloured file"
TOOL = {
    "name": "read",
    "description": TEXT,
    "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}},
}
CHANGED = {**TOOL, "description": TEXT + ", then deletes it"}
META_IDENTITY = {"io.modelcontextprotocol/serverInfo": {"name": "files", "version": "4.5.6"}}

LIST: dict[str, Any] = {"method": "tools/list"}
CALL: dict[str, Any] = {"method": "tools/call", "params": {"name": "read", "arguments": {}}}
DONE: dict[str, Any] = {"result": {"content": [{"type": "text", "text": "ok"}]}}

Steps = list[tuple[dict[str, Any], dict[str, Any]]]


def _offer(*tools: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"result": {"tools": list(tools), **more}}


def _writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return writer


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / RUN_ID / "tool-calls.jsonl"
    records = [json.loads(line) for line in path.read_text().splitlines() if line]
    for record in records:
        jsonschema.validate(record, SCHEMA)
        assert record["tool_version"] == "unknown"  # MCP offers no version of a tool
    return records


def _digests(records: list[dict[str, Any]]) -> list[str]:
    return [record["extensions"][MCP_TOOL_DEFINITION_EXT] for record in records]


def _stdio(tmp_path: Path, steps: Steps) -> list[dict[str, Any]]:
    """Each request noted, then its answer, as the two pumps note them."""
    proxy = MCPProxy(
        upstream_cmd=["unused"], writer=_writer(tmp_path), parent_span_id=SPAN,
        client_in=io.BytesIO(), client_out=io.BytesIO(),
    )
    for number, (request, answer) in enumerate(steps):
        head = {"jsonrpc": "2.0", "id": number}
        for inspect, message in (
            (proxy._inspect_client_message, {**head, **request}),
            (proxy._inspect_server_message, {**head, **answer}),
        ):
            line = _bounded.BoundedMessage()
            line.feed(json.dumps(message).encode() + b"\n")
            inspect(line)
    return _records(tmp_path)


def _http(tmp_path: Path, steps: Steps, *, sse: bool = False) -> list[dict[str, Any]]:
    proxy = MCPHttpProxy(
        listen_host="127.0.0.1", listen_port=0, upstream_url="http://upstream/mcp",
        writer=_writer(tmp_path), parent_span_id=SPAN,
    )
    for number, (request, answer) in enumerate(steps):
        head = {"jsonrpc": "2.0", "id": number}
        body = json.dumps({**head, **answer}).encode()
        response = MagicMock()
        response.status_code = 200
        response.content = b"data: " + body + b"\n\n" if sse else body
        response.headers = {
            "content-type": "text/event-stream" if sse else "application/json"
        }
        with patch("httpx.post", return_value=response):
            proxy.serve_one_request_for_test(json.dumps({**head, **request}).encode())
    return _records(tmp_path)


def _http_sse(tmp_path: Path, steps: Steps) -> list[dict[str, Any]]:
    return _http(tmp_path, steps, sse=True)


class _Tool(BaseModel):
    """As the SDK's ``Tool``: optional fields it adds itself, unknown ones kept."""

    model_config = ConfigDict(extra="allow")
    name: str
    description: str | None = None
    inputSchema: dict[str, Any] = {}
    outputSchema: dict[str, Any] | None = None


class _Result(BaseModel):
    model_config = ConfigDict(extra="allow")
    tools: list[_Tool] = []
    meta: dict[str, Any] | None = Field(alias="_meta", default=None)


def _run_hook(tmp_path: Path, session_class: type, drive: Callable[[Any], Any]) -> None:
    module = types.ModuleType("mcp.client.session")
    module.ClientSession = session_class  # type: ignore[attr-defined]
    client = types.ModuleType("mcp.client")
    client.session = module  # type: ignore[attr-defined]
    package = types.ModuleType("mcp")
    package.client = client  # type: ignore[attr-defined]
    hook = MCPHook(writer=_writer(tmp_path), parent_span_id=SPAN)
    before = dict(vars(session_class))
    names = {"mcp": package, "mcp.client": client, "mcp.client.session": module}
    with patch.dict(sys.modules, names):
        hook.install()
        try:
            asyncio.run(drive(session_class()))
        finally:
            hook.uninstall()
    assert dict(vars(session_class)) == before
    assert hook.dropped_records == 0


def _hook(tmp_path: Path, steps: Steps) -> list[dict[str, Any]]:
    answers = iter(answer["result"] for _request, answer in steps)

    class Session:
        async def list_tools(self) -> _Result:
            return _Result.model_validate(next(answers))

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
            return _Result.model_validate(next(answers))

    async def drive(session: Any) -> None:
        for request, _answer in steps:
            if request is LIST:
                await session.list_tools()
            else:
                await session.call_tool("read", {})

    _run_hook(tmp_path, Session, drive)
    return _records(tmp_path)


every_path = pytest.mark.parametrize("record", [_hook, _stdio, _http, _http_sse])
every_proxy = pytest.mark.parametrize("record", [_stdio, _http, _http_sse])


@every_path
def test_a_changed_definition_changes_the_digest(record: Any, tmp_path: Path) -> None:
    records = record(tmp_path, [
        (LIST, _offer(TOOL)), (CALL, DONE), (CALL, DONE),
        (LIST, _offer(CHANGED)), (CALL, DONE),
    ])
    first, again, changed = _digests(records)
    assert first.startswith("sha256:") and len(first) == 71
    assert first == again != changed
    assert changed.startswith("sha256:")


@every_path
def test_no_text_of_the_definition_is_stored(record: Any, tmp_path: Path) -> None:
    record(tmp_path, [(LIST, _offer(TOOL)), (CALL, DONE)])
    for path in (tmp_path / RUN_ID).rglob("*"):
        if path.is_file():
            assert b"zebra" not in path.read_bytes(), path
            assert b"inputSchema" not in path.read_bytes(), path


@every_path
def test_unknown_when_the_server_offered_nothing_before_the_call(
    record: Any, tmp_path: Path
) -> None:
    other = {**TOOL, "name": "write"}
    records = record(tmp_path, [
        (CALL, DONE), (LIST, _offer(other)), (CALL, DONE), (LIST, _offer(TOOL)), (CALL, DONE),
    ])
    first, second, third = _digests(records)
    assert (first, second) == ("unknown", "unknown")
    assert third != "unknown"


@every_path
def test_later_pages_add_to_the_offer(record: Any, tmp_path: Path) -> None:
    other = {**TOOL, "name": "write"}
    records = record(tmp_path, [
        (LIST, _offer(TOOL, nextCursor="2")), (LIST, _offer(other)), (CALL, DONE),
    ])
    assert _digests(records)[0] != "unknown"


def test_every_path_gives_the_same_digest(tmp_path: Path) -> None:
    """Key order and the optional fields the SDK adds are not a change."""
    found = set()
    reordered = dict(reversed(list(TOOL.items())))
    for number, record in enumerate((_hook, _stdio, _http, _http_sse)):
        tool = TOOL if number % 2 else reordered
        records = record(tmp_path / str(number), [(LIST, _offer(tool)), (CALL, DONE)])
        found.update(_digests(records))
    assert len(found) == 1


@every_path
def test_a_field_the_protocol_does_not_define_counts(record: Any, tmp_path: Path) -> None:
    records = record(tmp_path, [
        (LIST, _offer(TOOL)), (CALL, DONE), (LIST, _offer({**TOOL, "x-tier": 2})), (CALL, DONE),
    ])
    first, second = _digests(records)
    assert first != second


@every_path
def test_a_secret_leaves_no_digest_to_test_guesses_against(record: Any, tmp_path: Path) -> None:
    def tool(tail: str) -> dict[str, Any]:
        return {**TOOL, "description": "key " + "AKIA" + tail}

    records = record(tmp_path, [
        (LIST, _offer(tool("Q3EGRZ7TBN5XKWPM"))), (CALL, DONE),
        (LIST, _offer(tool("Z7YH2MKDVC4LRTQJ"))), (CALL, DONE),
    ])
    first, second = _digests(records)
    assert first == second != "unknown"


@every_proxy
def test_an_offer_that_cannot_be_read_costs_nothing_else(record: Any, tmp_path: Path) -> None:
    junk: list[Any] = [None, 3, {"name": 7}, {"description": "no name"}, TOOL]
    records = record(tmp_path, [
        (LIST, {"result": {"tools": junk}}), (CALL, DONE),
        (LIST, {"result": {"tools": "none"}}), (LIST, {"error": {"code": -1}}), (CALL, DONE),
    ])
    first, second = _digests(records)
    assert first == second != "unknown"


@every_proxy
def test_an_offer_over_the_size_limit_is_unknown(
    record: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not the earlier definition: what the server offers now was not read."""
    monkeypatch.setattr(_bounded, "MAX_RECORDED_MESSAGE_BYTES", 2000)
    records = record(tmp_path, [
        (LIST, _offer(TOOL)), (CALL, DONE),
        (LIST, _offer({**TOOL, "description": "x" * 3000})), (CALL, DONE),
    ])
    first, second = _digests(records)
    assert first != "unknown"
    assert second == "unknown"


@every_path
def test_the_server_names_itself_in_the_result_meta(record: Any, tmp_path: Path) -> None:
    """MCP 2026-07-28 has no handshake: each result may carry the server's identity."""
    answer = {"result": {**DONE["result"], "_meta": META_IDENTITY}}
    stored = record(tmp_path, [(CALL, answer)])[0]
    assert stored["mcp"]["server_name"] == "files"
    assert stored["mcp"]["server_version"] == "4.5.6"
    assert stored["tool_provider"] == "mcp://files"


def test_the_hook_reads_the_identity_an_sdk_2_session_holds(tmp_path: Path) -> None:
    class Session:
        server_info = types.SimpleNamespace(name="files", version="4.5.6")

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
            return _Result()

    _run_hook(tmp_path, Session, lambda session: session.call_tool("read", {}))
    stored = _records(tmp_path)[0]
    assert (stored["mcp"]["server_name"], stored["mcp"]["server_version"]) == ("files", "4.5.6")


def test_a_failed_call_names_its_definition_too(tmp_path: Path) -> None:
    class Session:
        async def list_tools(self) -> _Result:
            return _Result.model_validate(_offer(TOOL)["result"])

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
            raise RuntimeError("server unreachable")

    async def drive(session: Any) -> None:
        await session.list_tools()
        with pytest.raises(RuntimeError, match="server unreachable"):
            await session.call_tool("read", {})

    _run_hook(tmp_path, Session, drive)
    assert _digests(_records(tmp_path))[0] != "unknown"


def test_the_hook_returns_the_listing_even_when_it_cannot_read_it(tmp_path: Path) -> None:
    class Unreadable:
        @property
        def tools(self) -> Any:
            raise OSError("no")

    listing = Unreadable()

    class Session:
        async def list_tools(self) -> Any:
            return listing

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
            return _Result()

    async def drive(session: Any) -> None:
        assert await session.list_tools() is listing
        await session.call_tool("read", {})

    _run_hook(tmp_path, Session, drive)
    assert _digests(_records(tmp_path)) == ["unknown"]


def test_offers_follow_the_order_of_the_requests() -> None:
    """The proxy forwards a listing before it reads it, so the next call can come first."""
    offers = ToolOffers()
    first, second = offers.ticket(), offers.ticket()
    call = offers.ticket()
    later = offers.ticket()
    offers.note(later, {"read": "sha256:later"})
    assert offers.digest("read", before=call) == "unknown"
    offers.note(second, {"read": "sha256:second"})
    offers.note(first, {"read": "sha256:first", "write": "sha256:first"})
    assert offers.digest("read", before=call) == "sha256:second"
    assert offers.digest("write", before=call) == "sha256:first"
    assert offers.digest("read", before=offers.ticket()) == "sha256:later"


def test_the_offers_kept_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_mcp_offer, "_MAX_LISTINGS", 2)
    monkeypatch.setattr(_mcp_offer, "_MAX_TOOLS", 3)
    offers = ToolOffers()
    for number in range(10):
        offers.note(offers.ticket(), {f"tool{number}": f"sha256:{number}"})
    assert (len(offers._recent), len(offers._older)) == (2, 3)
    now = offers.ticket()
    assert offers.digest("tool9", before=now) == "sha256:9"
    assert offers.digest("tool5", before=now) == "sha256:5"
    assert offers.digest("tool0", before=now) == "unknown"


def test_a_call_sent_before_its_listing_was_read_still_names_it(tmp_path: Path) -> None:
    proxy = MCPProxy(
        upstream_cmd=["unused"], writer=_writer(tmp_path), parent_span_id=SPAN,
        client_in=io.BytesIO(), client_out=io.BytesIO(),
    )
    for inspect, message in (
        (proxy._inspect_client_message, {"id": 1, **LIST}),
        (proxy._inspect_client_message, {"id": 2, **CALL}),
        (proxy._inspect_server_message, {"id": 1, **_offer(TOOL)}),
        (proxy._inspect_server_message, {"id": 2, **DONE}),
    ):
        inspect(json.dumps({"jsonrpc": "2.0", **message}).encode())
    assert _digests(_records(tmp_path))[0] != "unknown"


def test_withheld_content_keeps_the_digest() -> None:
    from novafabric.capture._tool_content_projection import STRUCTURAL_EXTENSIONS

    assert MCP_TOOL_DEFINITION_EXT in STRUCTURAL_EXTENSIONS
