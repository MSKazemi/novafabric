"""A ``tools/call`` answer whose ``resultType`` NovaFabric does not know is no success.

MCP 2026-07-28 (basic) lets extensions add values and has a client treat one it does
not recognise as invalid; an absent value means ``complete``. It was recorded as
``status: "success"`` and served back by mocked replay.
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from pydantic import BaseModel

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._mcp import MCPHook, mcp_tool_error
from novafabric.replay._contract import not_servable_reason

TOOL_SCHEMA = json.loads(
    (Path(__file__).resolve().parents[1] / "src" / "novafabric" / "schemas"
     / "tool-call.schema.json").read_text()
)
CONTENT = [{"type": "text", "text": "deleted"}]
#: Stands for server content that must not reach the error message.
MARKER = "zz-" + "server-value"
UNKNOWN: list[Any] = [MARKER, "x" * 5000, "Complete", "", 7, True, None, [MARKER], {"a": 1}]
CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "delete_file", "arguments": {"path": "x"}}}


def _wire(result: dict[str, Any]) -> BaseModel:
    """An SDK result model that dumps to *result* as given."""

    class _Wire(BaseModel):
        def model_dump(self, **_: Any) -> dict[str, Any]:
            return dict(result)

    return _Wire()


def _hook_record(tmp_path: Path, result: dict[str, Any]) -> dict[str, Any]:
    writer = CapsuleWriter(run_id="01HXTEST000000000000000000", base_dir=tmp_path)
    writer.open()
    MCPHook(writer=writer, parent_span_id="aabbccddeeff0011")._record_success(
        inner_self=object(), name="delete_file", arguments={"path": "x"},
        response=_wire(result), request_id="r1",
        started="2026-10-24T00:00:00Z", finished="2026-10-24T00:00:01Z", duration_ms=1,
    )
    record: dict[str, Any] = json.loads((writer.capsule_dir / "tool-calls.jsonl").read_text())
    return record


def _proxy_record(result: dict[str, Any]) -> dict[str, Any]:
    from novafabric.proxy.mcp_proxy import _record_from_http_call, _ServerIdentity

    return _record_from_http_call(
        request_envelope=CALL,
        response_envelope={"jsonrpc": "2.0", "id": 1, "result": result},
        started_at="2026-10-24T00:00:00Z", finished_at="2026-10-24T00:00:01Z",
        duration_ms=1000, parent_span_id="aabbccddeeff0011",
        server=_ServerIdentity(), streamed=False, chunk_count=0,
    )


@pytest.mark.parametrize("value", UNKNOWN, ids=lambda v: type(v).__name__)
def test_an_unrecognised_result_type_is_an_error_on_both_paths(
    tmp_path: Path, value: Any
) -> None:
    result = {"resultType": value, "content": CONTENT}
    for record in (_hook_record(tmp_path, result), _proxy_record(result)):
        assert record["status"] == "error"
        assert record["error"]["type"] == "McpUnknownResultType"
        assert record["result"] == result
        assert MARKER not in record["error"]["message"]
        assert len(record["error"]["message"]) < 200
        # An extension may define the value, so the record does not call it invalid.
        assert "not known to NovaFabric" in record["error"]["message"]
        assert "invalid" not in record["error"]["message"]
        jsonschema.validate(record, TOOL_SCHEMA)
        assert not_servable_reason(record)


def test_it_outranks_is_error() -> None:
    error = mcp_tool_error({"resultType": MARKER, "isError": True, "content": CONTENT})
    assert error is not None and error["type"] == "McpUnknownResultType"


@pytest.mark.parametrize("extra", [{}, {"resultType": "complete"}], ids=["absent", "complete"])
def test_a_known_or_absent_result_type_stays_a_success(
    tmp_path: Path, extra: dict[str, Any]
) -> None:
    result = {"content": CONTENT, **extra}
    for record in (_hook_record(tmp_path, result), _proxy_record(result)):
        assert record["status"] == "success" and "error" not in record
        assert not_servable_reason(record) is None


def test_the_same_error_type_on_another_transport_is_not_withheld_from_replay() -> None:
    record = {"transport": "python", "error": {"type": "McpUnknownResultType"}}
    from novafabric.capture._tool_codec import unservable_tool_record_reason

    assert unservable_tool_record_reason(record) is None


def test_the_stdio_proxy_forwards_the_answer_unchanged(tmp_path: Path) -> None:
    from novafabric.proxy.mcp_proxy import MCPProxy

    line = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "result": {"resultType": [MARKER], "content": CONTENT}}
    )
    server = f"import sys\nsys.stdin.readline()\nprint({line!r},flush=True)\n"
    writer = CapsuleWriter(run_id="01HXTEST000000000000000000", base_dir=tmp_path)
    writer.open()
    out = io.BytesIO()
    MCPProxy(
        upstream_cmd=[sys.executable, "-c", server], writer=writer,
        parent_span_id="aabbccddeeff0011",
        client_in=io.BytesIO(json.dumps(CALL).encode() + b"\n"), client_out=out,
    ).run()
    assert out.getvalue() == line.encode() + b"\n"
    record = json.loads((writer.capsule_dir / "tool-calls.jsonl").read_text())
    assert record["error"]["type"] == "McpUnknownResultType"


@pytest.mark.parametrize(
    "value", [MARKER, "x" * 5000, 7, None, [MARKER], {"a": 1}], ids=lambda v: type(v).__name__
)
def test_an_oversized_answer_does_not_lose_an_unrecognised_result_type(
    monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    from novafabric.proxy import _bounded

    monkeypatch.setattr(_bounded, "MAX_RECORDED_MESSAGE_BYTES", 16)
    message = _bounded.BoundedMessage()
    result = {"resultType": value, "content": CONTENT}
    message.feed(json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode())
    parsed, truncated = message.value()
    assert truncated
    assert mcp_tool_error(parsed["result"])["type"] == "McpUnknownResultType"  # type: ignore[index]


def test_mocked_replay_does_not_count_the_record_as_servable() -> None:
    from novafabric.replay._contract import is_servable_tool_record

    assert not is_servable_tool_record(_proxy_record({"resultType": MARKER}))


@pytest.mark.parametrize("policy", ["fail", "warn"])
def test_mocked_replay_refuses_the_call_and_never_runs_it(policy: str) -> None:
    from novafabric.replay._dispatcher import MockToolDispatcher
    from novafabric.replay._errors import ReplayToolRecordNotServableError

    live: list[str] = []

    async def original(*_: Any) -> None:
        live.append("ran")

    dispatcher = MockToolDispatcher(
        [_proxy_record({"resultType": MARKER, "content": CONTENT})],
        divergence_policy=policy, permitted_mutation_classes=frozenset({"unknown"}),
    )
    with pytest.raises(ReplayToolRecordNotServableError, match="not known to NovaFabric"):
        asyncio.run(dispatcher._call(original, None, "delete_file", {"path": "x"}, (), {}))
    assert live == []
