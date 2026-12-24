"""A ``resultType: "task"`` answer is known, and is not the tool's result.

The MCP Tasks extension (2026-07-28) reserves the value: the server answers
``tools/call`` with a handle and the client fetches the result later. It was recorded
as ``McpUnknownResultType``, "the answer is invalid", and refused by mocked replay.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from pydantic import BaseModel, ConfigDict
from test_mcp_unknown_result_type_is_invalid import (
    TOOL_SCHEMA,
    _hook_record,
    _proxy_record,
)

from novafabric.replay._contract import not_servable_reason

HANDLE: dict[str, Any] = {"resultType": "task", "taskId": "t1", "status": "working"}


@pytest.mark.parametrize("status", ["working", "completed", "failed"])
def test_both_paths_record_a_known_but_unfinished_call(tmp_path: Path, status: str) -> None:
    handle = {**HANDLE, "status": status}
    for record in (_hook_record(tmp_path, handle), _proxy_record(handle)):
        assert record["status"] == "error"
        assert record["error"]["type"] == "McpTaskCreated"
        assert "invalid" not in record["error"]["message"]
        assert record["result"] == handle
        jsonschema.validate(record, TOOL_SCHEMA)
        assert not_servable_reason(record) is None


def _replay(policy: str = "fail") -> Any:
    from novafabric.replay._dispatcher import MockToolDispatcher

    async def original(*_: Any) -> None:
        raise AssertionError("the tool ran")

    dispatcher = MockToolDispatcher(
        [_proxy_record(HANDLE)],
        divergence_policy=policy, permitted_mutation_classes=frozenset({"unknown"}),
    )
    return asyncio.run(dispatcher._call(original, None, "delete_file", {"path": "x"}, (), {}))


def test_replay_returns_the_handle(monkeypatch: pytest.MonkeyPatch) -> None:
    mcp_types = pytest.importorskip("mcp.types")

    class _Task(BaseModel):
        model_config = ConfigDict(extra="allow")
        taskId: str

    monkeypatch.setattr(mcp_types, "CreateTaskResult", _Task, raising=False)
    result = _replay()
    assert isinstance(result, _Task)
    assert result.model_dump() == HANDLE


def test_replay_raises_when_the_sdk_cannot_represent_the_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp_types = pytest.importorskip("mcp.types")
    from novafabric.replay._errors import ReplayRecordedToolError

    monkeypatch.delattr(mcp_types, "CreateTaskResult", raising=False)
    with pytest.raises(ReplayRecordedToolError, match="McpTaskCreated"):
        _replay()
