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
import threading
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import jsonschema
import pytest
from pydantic import BaseModel, ConfigDict, Field

from novafabric.capture import _locks, _mcp_offer
from novafabric.capture._mcp_offer import ToolOffers
from novafabric.capture._tool_codec import MCP_TOOL_DEFINITION_EXT
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._mcp import MCPHook, _is_first_page
from novafabric.capture.secrets import redact_json_strings
from novafabric.mcp.exchanges import payload_digest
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
NEXT_PAGE: dict[str, Any] = {"method": "tools/list", "params": {"cursor": "2"}}
CALL: dict[str, Any] = {"method": "tools/call", "params": {"name": "read", "arguments": {}}}
DONE: dict[str, Any] = {"result": {"content": [{"type": "text", "text": "ok"}]}}

Steps = list[tuple[dict[str, Any], dict[str, Any]]]


@pytest.fixture(autouse=True)
def _a_busy_machine_changes_no_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_mcp_offer, "WAIT_S", 30.0)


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
        async def list_tools(self, cursor: str | None = None) -> _Result:
            return _Result.model_validate(next(answers))

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
            return _Result.model_validate(next(answers))

    async def drive(session: Any) -> None:
        for request, _answer in steps:
            if request["method"] == "tools/list":
                await session.list_tools(**request.get("params", {}))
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
        (LIST, _offer(TOOL, nextCursor="2")), (NEXT_PAGE, _offer(other)), (CALL, DONE),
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
        (LIST, {"result": {"tools": "none"}}), (CALL, DONE),
        (LIST, _offer(TOOL)), (CALL, DONE),
        (LIST, {"error": {"code": -1}}), (CALL, DONE),
    ])
    first, malformed, again, refused = _digests(records)
    assert first == again != "unknown"
    assert malformed == refused == "unknown"  # nothing says what is offered now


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


def _expected(tool: dict[str, Any]) -> str:
    return payload_digest(redact_json_strings(tool))


def test_offers_follow_the_order_of_the_requests() -> None:
    """The proxy forwards a listing before it reads it, so the next call can come first."""
    write = {**TOOL, "name": "write"}
    offers = ToolOffers()
    first, second = offers.ask(first=True), offers.ask(first=False)
    call = offers.ticket()
    later = offers.ask(first=True)
    offers.note(later, {"tools": [CHANGED]})
    assert offers.digest("read", before=call) == "unknown"
    offers.note(second, {"tools": [TOOL]})
    offers.note(first, {"tools": [CHANGED, write]})
    assert offers.digest("read", before=call) == _expected(TOOL)
    assert offers.digest("write", before=call) == _expected(write)
    assert offers.digest("read", before=offers.ticket()) == _expected(CHANGED)


def _listed(offers: ToolOffers, *tools: dict[str, Any], first: bool = True) -> int:
    ticket = offers.ask(first=first)
    offers.note(ticket, {"tools": list(tools)})
    return ticket


def test_the_offers_kept_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_mcp_offer, "_MAX_LISTINGS", 2)
    offers = ToolOffers()
    for number in range(4):
        _listed(offers, {**TOOL, "name": f"tool{number}"}, first=number == 0)
    assert len(offers._listings) == 2
    now = offers.ticket()
    assert offers.digest("tool3", before=now) != "unknown"
    assert offers.digest("tool2", before=now) != "unknown"
    assert offers.digest("tool0", before=now) == "unknown"


def test_long_and_many_names_are_not_kept() -> None:
    """200 listings of 500 names of 1 kB each held 42 MB."""
    offers = ToolOffers()
    for page in range(200):
        _listed(offers, *({"name": f"{page}-{n}-" + "n" * 1000} for n in range(500)))
    assert not any(listing.tools for listing in offers._listings)
    assert offers.digest("0-0-" + "n" * 1000, before=offers.ticket()) == "unknown"

    for page in range(100):
        _listed(offers, *({"name": f"{page}-{n}"} for n in range(500)))
    kept = sum(listing.chars for listing in offers._listings)
    assert 0 < kept <= _mcp_offer._MAX_KEPT_CHARS
    assert offers.digest("99-499", before=offers.ticket()) != "unknown"


def test_what_did_not_fit_in_a_listing_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    offers = ToolOffers()
    _listed(offers, {**TOOL, "name": "write"}, TOOL)
    monkeypatch.setattr(_mcp_offer, "_MAX_KEPT_CHARS", 300)
    _listed(offers, {**TOOL, "name": "write"}, TOOL, first=False)
    now = offers.ticket()
    assert offers.digest("write", before=now) != "unknown"
    assert offers.digest("read", before=now) == "unknown"


def _redactions(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What is redacted for a digest, by which thread."""
    seen: list[Any] = []

    def counted(value: Any) -> Any:
        seen.append((value["name"], threading.current_thread()))
        return redact_json_strings(value)

    monkeypatch.setattr(_mcp_offer, "redact_json_strings", counted)
    return seen


@every_path
def test_only_the_tool_that_is_called_is_digested_and_once(
    record: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Redaction costs about 4 s of CPU per MB: 500 tools stopped the event loop."""
    seen = _redactions(monkeypatch)
    many = [{**TOOL, "name": f"tool{n}"} for n in range(500)]
    records = record(tmp_path, [
        (LIST, _offer(*many, TOOL)), (CALL, DONE), (CALL, DONE),
        (LIST, _offer(*many, TOOL)), (CALL, DONE),
    ])
    assert set(_digests(records)) == {_expected(TOOL)}
    assert [name for name, _thread in seen] == ["read"]
    assert seen[0][1] is not threading.current_thread()


@every_path
def test_a_definition_over_the_size_limit_is_not_digested(
    record: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _redactions(monkeypatch)
    huge = {**TOOL, "description": "x" * (_mcp_offer._MAX_DEFINITION_CHARS + 1)}
    records = record(tmp_path, [(LIST, _offer(huge)), (CALL, DONE)])
    assert _digests(records) == ["unknown"]
    assert seen == []


@every_path
def test_a_digest_that_takes_too_long_is_unknown_and_delays_nothing(
    record: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def slow(value: Any) -> Any:
        assert release.wait(60)
        return redact_json_strings(value)

    monkeypatch.setattr(_mcp_offer, "redact_json_strings", slow)
    monkeypatch.setattr(_mcp_offer, "WAIT_S", 0.01)
    try:
        records = record(tmp_path / "slow", [(LIST, _offer(TOOL)), (CALL, DONE)])
        assert _digests(records) == ["unknown"]
    finally:
        release.set()
    assert _locks.drain_deferred(60)


def test_the_definitions_waiting_for_the_worker_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs: list[Any] = []
    monkeypatch.setattr(_mcp_offer, "defer", lambda *job: jobs.append(job))
    offers = ToolOffers()
    _listed(offers, *({**TOOL, "name": f"tool{n}"} for n in range(100)))
    now = offers.ticket()
    for _again in range(2):
        for number in range(100):
            offers.prepare(f"tool{number}", before=now)
    assert len(jobs) == _mcp_offer._MAX_JOBS


class _Sink:
    """A client of the HTTP proxy, and what had been read when its answer came."""

    def __init__(self, proxy: MCPHttpProxy) -> None:
        self.proxy = proxy
        self.seen: list[tuple[str, bool]] = []

    def start(self, status: int, *_more: Any) -> None:
        self._note("start")

    def write(self, piece: bytes) -> None:
        self._note("write")

    def end(self) -> None:
        self._note("end")

    def _note(self, what: str) -> None:
        self.seen.append((what, any(x.tools for x in self.proxy._state.offers._listings)))


@pytest.mark.parametrize("sse", [False, True])
def test_a_listing_is_answered_before_it_is_read(sse: bool, tmp_path: Path) -> None:
    proxy = MCPHttpProxy(
        listen_host="127.0.0.1", listen_port=0, upstream_url="http://upstream/mcp",
        writer=_writer(tmp_path), parent_span_id=SPAN,
    )
    body = json.dumps({"jsonrpc": "2.0", "id": 1, **_offer(TOOL)}).encode()
    upstream = MagicMock()
    upstream.status_code = 200
    upstream.headers = {"content-type": "text/event-stream" if sse else "application/json"}
    upstream.iter_bytes.return_value = iter([b"data: " + body + b"\n\n" if sse else body])
    stream = MagicMock()
    stream.__enter__.return_value = upstream
    stream.__exit__.return_value = False
    sink = _Sink(proxy)
    locked: list[bool] = []
    note = proxy._state.offers.note

    def noted(ticket: int, result: Any) -> None:
        locked.append(proxy._flight_lock.locked())
        note(ticket, result)

    with (
        patch("httpx.Client.stream", return_value=stream),
        patch.object(proxy._state.offers, "note", noted),
    ):
        proxy._relay(json.dumps({"jsonrpc": "2.0", "id": 1, **LIST}).encode(), None, sink)
    assert sink.seen == [("start", False), ("write", False), *([("end", False)] if sse else [])]
    assert locked == [False]
    offers = proxy._state.offers
    assert offers.digest("read", before=offers.ticket()) == _expected(TOOL)
    assert proxy._flights == {}


def _stdio_lines(tmp_path: Path, *lines: tuple[str, dict[str, Any]]) -> list[str]:
    proxy = MCPProxy(
        upstream_cmd=["unused"], writer=_writer(tmp_path), parent_span_id=SPAN,
        client_in=io.BytesIO(), client_out=io.BytesIO(),
    )
    for side, message in lines:
        inspect = (
            proxy._inspect_client_message if side == "client" else proxy._inspect_server_message
        )
        inspect(json.dumps({"jsonrpc": "2.0", **message}).encode())
    return _digests(_records(tmp_path))


def test_a_call_answered_before_the_listing_asked_for_ahead_of_it(tmp_path: Path) -> None:
    """The definition it had is not known; the earlier one was named."""
    earlier, unordered, after = _stdio_lines(
        tmp_path,
        ("client", {"id": 1, **LIST}), ("server", {"id": 1, **_offer(TOOL)}),
        ("client", {"id": 2, **CALL}), ("server", {"id": 2, **DONE}),
        ("client", {"id": 3, **LIST}), ("client", {"id": 4, **CALL}),
        ("server", {"id": 4, **DONE}), ("server", {"id": 3, **_offer(CHANGED)}),
        ("client", {"id": 5, **CALL}), ("server", {"id": 5, **DONE}),
    )
    assert (earlier, unordered, after) == (_expected(TOOL), "unknown", _expected(CHANGED))


def test_a_listing_answered_under_another_id_is_not_known(tmp_path: Path) -> None:
    """The server answers ``"2"`` to ``2``: the earlier definition was named."""
    digests = _stdio_lines(
        tmp_path,
        ("client", {"id": 1, **LIST}), ("server", {"id": 1, **_offer(TOOL)}),
        ("client", {"id": 2, **LIST}), ("server", {"id": "2", **_offer(CHANGED)}),
        ("client", {"id": 3, **CALL}), ("server", {"id": 3, **DONE}),
    )
    assert digests == ["unknown"]


@every_path
def test_a_tool_that_is_not_offered_any_more_is_unknown(record: Any, tmp_path: Path) -> None:
    other = {**TOOL, "name": "write"}
    records = record(tmp_path, [
        (LIST, _offer(TOOL)), (CALL, DONE), (LIST, _offer(other)), (CALL, DONE),
    ])
    first, gone = _digests(records)
    assert (first, gone) == (_expected(TOOL), "unknown")


def test_the_hook_reads_the_cursor_wherever_the_sdk_takes_it() -> None:
    page = types.SimpleNamespace(cursor="2")
    start = types.SimpleNamespace(cursor=None)
    assert _is_first_page((), {})
    assert _is_first_page((None,), {"params": start})
    assert not _is_first_page(("2",), {})
    assert not _is_first_page((), {"cursor": "2"})
    assert not _is_first_page((), {"params": page})


def test_a_session_that_takes_no_attribute_keeps_its_record(tmp_path: Path) -> None:
    """The identity in the answer could not be put on the session, and the record was lost."""

    class Session:
        __slots__ = ()

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
            return _Result.model_validate({"_meta": META_IDENTITY})

    _run_hook(tmp_path, Session, lambda session: session.call_tool("read", {}))
    stored = _records(tmp_path)[0]
    assert stored["tool_provider"] == "mcp://files"
    assert (stored["mcp"]["server_name"], stored["mcp"]["server_version"]) == ("files", "4.5.6")
    assert _digests([stored]) == ["unknown"]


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


@pytest.mark.parametrize("fails", [False, True])
def test_the_event_loop_runs_on_while_a_digest_is_awaited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """The wait for the digest slept on the loop, so every other task stood still."""
    may_digest = threading.Event()

    def _held(value: Any) -> str:
        assert may_digest.wait(20)
        return payload_digest(value)

    monkeypatch.setattr(_mcp_offer, "payload_digest", _held)
    # Only for the old code: it would wait on the loop for all of this time.
    monkeypatch.setattr(_mcp_offer, "WAIT_S", 5.0)

    class Session:
        async def list_tools(self) -> _Result:
            return _Result.model_validate(_offer(TOOL)["result"])

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
            if fails:
                raise RuntimeError("server unreachable")
            return _Result()

    async def another_task() -> None:
        may_digest.set()

    async def drive(session: Any) -> None:
        await session.list_tools()
        other = asyncio.create_task(another_task())
        if fails:
            with pytest.raises(RuntimeError, match="server unreachable"):
                await session.call_tool("read", {})
        else:
            await session.call_tool("read", {})
        await other

    _run_hook(tmp_path, Session, drive)
    assert _digests(_records(tmp_path))[0].startswith("sha256:")


def test_a_call_cancelled_while_its_digest_is_awaited_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def _held(value: Any) -> str:
        release.wait(20)
        return payload_digest(value)

    monkeypatch.setattr(_mcp_offer, "payload_digest", _held)

    class Session:
        async def list_tools(self) -> _Result:
            return _Result.model_validate(_offer(TOOL)["result"])

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
            return _Result()

    async def drive(session: Any) -> None:
        await session.list_tools()
        call = asyncio.create_task(session.call_tool("read", {}))
        await asyncio.sleep(0.01)  # inside the digest wait (_mcp_offer.WAIT_S)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

    try:
        _run_hook(tmp_path, Session, drive)
    finally:
        release.set()
    (stored,) = _records(tmp_path)
    assert stored["status"] == "success"
    assert _digests([stored]) == ["unknown"]


def _cancel_during_the_digest_wait(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caller: Callable[[Any, list[Any]], Any],
    cancel: bool,
) -> list[Any]:
    """Run *caller* while the digest is held, so its cancellation arrives after the answer."""
    release = threading.Event()

    def _held(value: Any) -> str:
        release.wait(20)
        return payload_digest(value)

    monkeypatch.setattr(_mcp_offer, "payload_digest", _held)

    class Session:
        async def list_tools(self) -> _Result:
            return _Result.model_validate(_offer(TOOL)["result"])

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
            return _Result()

    got: list[Any] = []

    async def drive(session: Any) -> None:
        await session.list_tools()
        call = asyncio.create_task(caller(session, got))
        if cancel:
            await asyncio.sleep(0.01)  # inside the digest wait (_mcp_offer.WAIT_S)
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
        else:
            await call

    try:
        _run_hook(tmp_path, Session, drive)
    finally:
        release.set()
    return got


defers_cancellation = pytest.mark.skipif(
    sys.version_info < (3, 13), reason="uncancel() withdraws a request from Python 3.13"
)


@defers_cancellation
def test_an_answer_that_arrived_is_returned_before_the_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def caller(session: Any, got: list[Any]) -> None:
        got.append(await session.call_tool("read", {}))
        await asyncio.sleep(0)  # the cancellation lands here
        got.append("not reached")

    got = _cancel_during_the_digest_wait(tmp_path, monkeypatch, caller, cancel=True)

    assert [type(item) for item in got] == [_Result]
    (stored,) = _records(tmp_path)
    assert stored["status"] == "success"
    assert _digests([stored]) == ["unknown"]


@defers_cancellation
def test_a_timeout_that_expires_after_the_answer_leaves_no_cancellation_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def caller(session: Any, got: list[Any]) -> None:
        async with asyncio.timeout(0.01):
            got.append(await session.call_tool("read", {}))
        await asyncio.sleep(0.01)
        got.append("went on")

    got = _cancel_during_the_digest_wait(tmp_path, monkeypatch, caller, cancel=False)

    assert [type(got[0]), got[1]] == [_Result, "went on"]


@every_path
def test_a_long_server_name_is_cut_and_says_so(record: Any, tmp_path: Path) -> None:
    identity = {"name": "n" * 5000, "version": "v" * 256}
    meta = {"io.modelcontextprotocol/serverInfo": identity}
    stored = record(tmp_path, [(CALL, {"result": {**DONE["result"], "_meta": meta}})])[0]
    assert stored["mcp"]["server_name"] == "n" * 255 + "…"
    assert stored["tool_provider"] == "mcp://" + "n" * 255 + "…"
    assert stored["mcp"]["server_version"] == "v" * 256


def test_a_long_name_an_sdk_2_session_holds_is_cut_too(tmp_path: Path) -> None:
    class Session:
        server_info = types.SimpleNamespace(name="n" * 5000, version="v" * 5000)

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
            return _Result()

    _run_hook(tmp_path, Session, lambda session: session.call_tool("read", {}))
    stored = _records(tmp_path)[0]
    assert stored["mcp"]["server_name"] == "n" * 255 + "…"
    assert stored["mcp"]["server_version"] == "v" * 255 + "…"
