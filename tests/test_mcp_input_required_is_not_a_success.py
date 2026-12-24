"""An MCP ``input_required`` answer is not a successful tool call.

MCP 2026-07-28 (Multi Round-Trip Requests) lets a server answer ``tools/call`` with
a result whose ``resultType`` is ``"input_required"``: the tool has not completed,
and the client retries the request with the input asked for. It is a JSON-RPC
*result* with no ``isError``, so the hook and both proxy builders recorded it as
``status: "success"``. Mocked replay must still hand the answer back: the original
call returned it.
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import patch

import jsonschema
import pytest
from pydantic import BaseModel, ConfigDict

from novafabric.capture.capsule import CapsuleWriter
from novafabric.mcp.exchanges import is_exchange_leg

RUN_ID = "01HXTEST000000000000000000"
TOOL_SCHEMA = json.loads(
    (Path(__file__).resolve().parents[1] / "src" / "novafabric" / "schemas"
     / "tool-call.schema.json").read_text()
)
PROMPT = "Really delete the ledger?"
INPUT_REQUIRED: dict[str, Any] = {
    "resultType": "input_required",
    "inputRequests": {"confirm": {
        "method": "elicitation/create",
        "params": {"message": PROMPT, "requestedSchema": {"type": "object"}},
    }},
    "requestState": "opaque-state",
}
COMPLETE: dict[str, Any] = {
    "resultType": "complete", "content": [{"type": "text", "text": "deleted"}],
}
CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "delete_file", "arguments": {"path": "x"}}}


class _Wire(BaseModel):
    """Stands in for the SDK's result model: dumps to what travelled on the wire."""

    model_config = ConfigDict(extra="allow")


def _writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return writer


def _records(writer: CapsuleWriter) -> list[dict[str, Any]]:
    text = (writer.capsule_dir / "tool-calls.jsonl").read_text()
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    # The input requests have records of their own (test_mcp_multi_round_trip_records.py).
    return [r for r in records if not is_exchange_leg(r)]


def _assert_input_required(record: dict[str, Any]) -> None:
    assert record["status"] == "error"
    assert record["error"]["type"] == "McpInputRequired"
    assert PROMPT not in record["error"]["message"]  # the server's prompt is content
    jsonschema.validate(record, TOOL_SCHEMA)


def test_the_hook_does_not_record_an_input_required_round_as_success(tmp_path: Path) -> None:
    from novafabric.capture.hooks._mcp import MCPHook

    answers = [_Wire.model_validate(INPUT_REQUIRED), _Wire.model_validate(COMPLETE)]

    class _Session:
        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Wire:
            return answers.pop(0)

    session_mod = types.ModuleType("mcp.client.session")
    session_mod.ClientSession = _Session  # type: ignore[attr-defined]
    client_mod = types.ModuleType("mcp.client")
    client_mod.session = session_mod  # type: ignore[attr-defined]
    mcp = types.ModuleType("mcp")
    mcp.client = client_mod  # type: ignore[attr-defined]
    writer = _writer(tmp_path)
    hook = MCPHook(writer=writer, parent_span_id="aabbccddeeff0011")
    fake = {"mcp": mcp, "mcp.client": client_mod, "mcp.client.session": session_mod}
    with patch.dict(sys.modules, fake):
        hook.install()
        try:
            async def two_rounds() -> None:
                await _Session().call_tool("delete_file", {"path": "x"})
                await _Session().call_tool("delete_file", {"path": "x"})

            asyncio.run(two_rounds())
        finally:
            hook.uninstall()
    first, retry = _records(writer)
    _assert_input_required(first)
    assert first["result"] == INPUT_REQUIRED
    assert retry["status"] == "success" and "error" not in retry


def test_the_stdio_proxy_records_an_input_required_round_and_its_retry(tmp_path: Path) -> None:
    from novafabric.proxy.mcp_proxy import MCPProxy

    server = (
        "import json,sys\n"
        "for line in sys.stdin:\n"
        "    m=json.loads(line)\n"
        f"    r={COMPLETE!r} if m['id']==2 else {INPUT_REQUIRED!r}\n"
        "    print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':r}),flush=True)\n"
    )
    writer = _writer(tmp_path)
    requests = b"".join(json.dumps({**CALL, "id": i}).encode() + b"\n" for i in (1, 2))
    MCPProxy(
        upstream_cmd=[sys.executable, "-c", server], writer=writer,
        parent_span_id="aabbccddeeff0011",
        client_in=io.BytesIO(requests), client_out=io.BytesIO(),
    ).run()
    first, retry = sorted(_records(writer), key=lambda r: r["mcp"]["request_id"])
    _assert_input_required(first)
    assert first["mcp"]["response_envelope"]["result"] == INPUT_REQUIRED
    assert retry["status"] == "success" and retry["result"] == COMPLETE


@pytest.mark.parametrize(
    ("result", "status"), [(INPUT_REQUIRED, "error"), (COMPLETE, "success")]
)
def test_the_http_proxy_builder_reads_the_result_type(
    result: dict[str, Any], status: str
) -> None:
    from novafabric.proxy.mcp_proxy import _record_from_http_call, _ServerIdentity

    record = _record_from_http_call(
        request_envelope=CALL,
        response_envelope={"jsonrpc": "2.0", "id": 1, "result": result},
        started_at="2026-10-24T00:00:00Z", finished_at="2026-10-24T00:00:01Z",
        duration_ms=1000, parent_span_id="aabbccddeeff0011",
        server=_ServerIdentity(), streamed=False, chunk_count=0,
    )
    assert record["status"] == status
    assert record["result"] == result
    jsonschema.validate(record, TOOL_SCHEMA)


def test_an_oversized_answer_keeps_its_result_type(monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.proxy import _bounded

    monkeypatch.setattr(_bounded, "MAX_RECORDED_MESSAGE_BYTES", 16)
    message = _bounded.BoundedMessage()
    message.feed(json.dumps({"jsonrpc": "2.0", "id": 1, "result": INPUT_REQUIRED}).encode())
    parsed, truncated = message.value()
    assert truncated
    assert parsed["result"] == {"resultType": "input_required"}


def _recorded() -> dict[str, Any]:
    return {
        "transport": "mcp", "status": "error", "result": INPUT_REQUIRED,
        "error": {"type": "McpInputRequired", "message": "m", "traceback_ref": None},
        "mcp": {"response_envelope": {"jsonrpc": "2.0", "id": 1, "result": INPUT_REQUIRED}},
    }


def test_replay_returns_the_input_required_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    mcp_types = pytest.importorskip("mcp.types")
    from novafabric.replay._dispatcher import _mcp_result_from_record

    monkeypatch.setattr(mcp_types, "InputRequiredResult", _Wire, raising=False)
    result = _mcp_result_from_record(_recorded())
    assert isinstance(result, _Wire)
    assert result.model_dump() == INPUT_REQUIRED


def test_replay_raises_when_the_sdk_has_no_input_required_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp_types = pytest.importorskip("mcp.types")
    from novafabric.replay._dispatcher import _mcp_result_from_record
    from novafabric.replay._errors import ReplayRecordedToolError

    monkeypatch.delattr(mcp_types, "InputRequiredResult", raising=False)
    # Such an SDK never handed this answer to the caller, so replay does not invent one.
    with pytest.raises(ReplayRecordedToolError, match="McpInputRequired"):
        _mcp_result_from_record(_recorded())
