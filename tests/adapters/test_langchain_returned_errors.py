"""A LangChain tool that *returns* its failure is a failed call, not a success."""
from __future__ import annotations

from typing import Any

import pytest

from novafabric.adapters._langchain_tool_message import reports_error
from novafabric.capture import _tool_codec as codec
from novafabric.replay._contract import TOOL_SURFACE_LANGCHAIN, is_unserved_failure

pytest.importorskip("langchain_core")


def _message(status: str) -> Any:
    from langchain_core.messages import ToolMessage

    return ToolMessage(content="c", tool_call_id="call-0", status=status)


@pytest.mark.parametrize(("status", "expected"), [("error", True), ("success", False)])
def test_reports_error_reads_messages_and_commands(status: str, expected: bool) -> None:
    command = pytest.importorskip("langgraph.types").Command
    message = _message(status)

    assert reports_error(message) is expected
    assert reports_error(command(update={"messages": [message]})) is expected
    assert reports_error(command(update=[("messages", [message])])) is expected
    assert reports_error({"status": "error"}) is False


def _record(surface: str, returned: bool) -> dict[str, Any]:
    ext: dict[str, Any] = {codec.TOOL_SURFACE_EXT: surface}
    if returned:
        ext[codec.RETURNED_ERROR_EXT] = True
    return {"status": "error", "extensions": ext}


def test_only_a_returned_langchain_error_is_servable() -> None:
    assert is_unserved_failure(_record(TOOL_SURFACE_LANGCHAIN, True)) is False
    assert is_unserved_failure(_record(TOOL_SURFACE_LANGCHAIN, False)) is True
    assert is_unserved_failure(_record("smolagents.tool", True)) is True
    assert is_unserved_failure({"status": "success"}) is False
