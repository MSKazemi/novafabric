"""MCP tool calls that used to leave no record: batches, cancellations, id clashes."""
from __future__ import annotations

import asyncio
import io
import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.hooks._mcp import MCPHook
from novafabric.cli._proxy_capsule import proxy_writer
from novafabric.proxy._relay import read_request_body
from novafabric.proxy.mcp_proxy import MCPHttpProxy, MCPProxy

_SPAN = "0" * 16
_AT = "2026-01-01T00:00:00.000000Z"


def _writer(root: Path) -> Any:
    writer = proxy_writer(root / "runs" / "01HXMCPLOSTCALLS0000000000")
    writer.open()
    return writer


def _rows(writer: Any) -> list[tuple[str, str]]:
    path = writer.capsule_dir / "tool-calls.jsonl"
    if not path.exists():
        return []
    return [
        (row["tool_name"], row["status"])
        for row in map(json.loads, path.read_text().splitlines())
    ]


def _request(rpc_id: Any, name: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "method": "tools/call", "params": {"name": name}}


def _result(rpc_id: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "result": {"content": []}}


def _line(message: Any) -> bytes:
    return json.dumps(message).encode() + b"\n"


def _stdio(writer: Any) -> MCPProxy:
    return MCPProxy(
        upstream_cmd=["unused"], writer=writer, parent_span_id=_SPAN,
        client_in=io.BytesIO(), client_out=io.BytesIO(),
    )


def _http(writer: Any) -> MCPHttpProxy:
    return MCPHttpProxy(
        listen_host="127.0.0.1", listen_port=1, upstream_url="http://127.0.0.1:9/mcp",
        writer=writer, parent_span_id=_SPAN,
    )


def test_stdio_batch_records_each_call(tmp_path: Path) -> None:
    writer = _writer(tmp_path)
    proxy = _stdio(writer)
    proxy._inspect_client_message(_line([_request(1, "a"), _request(2, "b")]))
    proxy._inspect_server_message(
        _line([_result(1), {"jsonrpc": "2.0", "id": 2, "error": {"code": 1, "message": "no"}}])
    )
    assert _rows(writer) == [("a", "success"), ("b", "error")]


@pytest.mark.parametrize("content_type", ["application/json", "text/event-stream"])
def test_http_batch_records_each_call(tmp_path: Path, content_type: str) -> None:
    writer = _writer(tmp_path)
    answer = json.dumps([_result(1)])
    body = answer if content_type == "application/json" else f"data: {answer}\n\n"
    _http(writer)._after_response(
        [_request(1, "answered"), _request(2, "unanswered")],
        content_type, body.encode(), _AT, 1,
    )
    assert _rows(writer) == [("answered", "success"), ("unanswered", "error")]


def test_http_batch_refused_whole_or_unreachable_records_errors(tmp_path: Path) -> None:
    writer = _writer(tmp_path)
    proxy = _http(writer)
    refusal = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "no batches"}}
    proxy._after_response(
        [_request(1, "a")], "application/json", json.dumps(refusal).encode(), _AT, 1,
    )
    body = proxy._unreachable([_request(2, "b"), _request(3, "c")], "down", _AT, 0.0)
    assert [entry["id"] for entry in json.loads(body)] == [2, 3]
    assert _rows(writer) == [("a", "error"), ("b", "error"), ("c", "error")]


def test_ids_of_different_types_are_different_calls(tmp_path: Path) -> None:
    writer = _writer(tmp_path)
    proxy = _stdio(writer)
    proxy._inspect_client_message(_line(_request(1, "int")))
    proxy._inspect_client_message(_line(_request("1", "str")))
    proxy._inspect_server_message(_line(_result(1)))
    proxy._inspect_server_message(_line(_result("1")))
    assert _rows(writer) == [("int", "success"), ("str", "success")]


def test_a_stringified_response_id_still_matches(tmp_path: Path) -> None:
    writer = _writer(tmp_path)
    proxy = _stdio(writer)
    proxy._inspect_client_message(_line(_request(42, "a")))
    proxy._inspect_server_message(_line(_result("42")))
    assert _rows(writer) == [("a", "success")]


def test_a_reused_id_keeps_the_first_call(tmp_path: Path) -> None:
    writer = _writer(tmp_path)
    proxy = _stdio(writer)
    proxy._inspect_client_message(_line(_request(1, "first")))
    proxy._inspect_client_message(_line(_request(1, "second")))
    proxy._inspect_server_message(_line(_result(1)))
    assert _rows(writer) == [("first", "error"), ("second", "success")]


@pytest.mark.parametrize("cancel", [True, False])
def test_sdk_hook_records_a_cancelled_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    class ClientSession:
        async def call_tool(self, name: str, arguments: Any = None) -> Any:
            await asyncio.sleep(10 if cancel else 0)
            return types.SimpleNamespace(content=[], isError=False)

    package, client, session = (
        types.ModuleType(name) for name in ("mcp", "mcp.client", "mcp.client.session")
    )
    session.ClientSession = ClientSession  # type: ignore[attr-defined]
    client.session = session  # type: ignore[attr-defined]
    package.client = client  # type: ignore[attr-defined]
    for module in (package, client, session):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    writer = _writer(tmp_path)
    hook = MCPHook(writer, _SPAN)
    hook.install()

    async def main() -> None:
        if cancel:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(ClientSession().call_tool("t"), 0.05)
        else:
            await ClientSession().call_tool("t")

    try:
        asyncio.run(main())
    finally:
        hook.uninstall()
    assert _rows(writer) == [("t", "error" if cancel else "success")]


@pytest.mark.parametrize(
    ("headers", "expected", "status"),
    [({"Transfer-Encoding": "chunked"}, None, 411), ({"Content-Length": "2"}, b"{}", None)],
)
def test_a_chunked_request_body_is_refused(
    headers: dict[str, str], expected: bytes | None, status: int | None
) -> None:
    errors: list[int] = []
    handler = types.SimpleNamespace(
        headers=headers, rfile=io.BytesIO(b"{}"),
        send_error=lambda code, message=None: errors.append(code),
    )
    assert read_request_body(handler) == expected
    assert errors == ([status] if status else [])
