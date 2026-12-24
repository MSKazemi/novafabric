"""An exception whose ``__str__`` raises is still recorded by every capture hook.

``str(exc)`` is user code. Each hook writes the record with a placeholder message
instead of losing it, and keeps the real text when there is one.
"""

from __future__ import annotations

import asyncio
import types
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.hooks._mcp import MCPHook
from novafabric.capture.hooks._ollama import OllamaAccumulator, apply_response
from novafabric.capture.hooks._openai import OpenAIHook
from novafabric.capture.hooks._sdk_errors import SDK_ERROR_EXT

SPAN = "0123456789abcdef"
AT = "2026-01-01T00:00:00.000000Z"
PLACEHOLDER = "(unprintable Unprintable)"


class Unprintable(Exception):
    status_code = 500

    def __str__(self) -> str:
        raise RuntimeError("str broke")


ERRORS = [(Unprintable(), PLACEHOLDER), (ValueError("boom"), "boom")]


class _ListWriter:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def append_model_call(self, rec: dict[str, Any]) -> None:
        self.records.append(rec)

    def append_tool_call(self, rec: dict[str, Any]) -> None:
        self.records.append(rec)


@pytest.mark.parametrize("hook_class", [OpenAIHook, AnthropicHook])
@pytest.mark.parametrize(("error", "message"), ERRORS)
def test_sdk_hooks_record_the_error(
    hook_class: type[Any], error: Exception, message: str
) -> None:
    writer = _ListWriter()
    hook_class(writer, SPAN)._record_error(AT, AT, 1, {"model": "m"}, error)

    (rec,) = writer.records
    assert rec["error"]["message"] == message
    detail = rec["extensions"][SDK_ERROR_EXT]
    assert detail["message"] == message
    # What replay needs beside the message is not lost with it.
    assert detail.get("status_code") == getattr(error, "status_code", None)


@pytest.mark.parametrize(("error", "message"), ERRORS)
def test_mcp_hook_records_the_error(error: Exception, message: str) -> None:
    writer = _ListWriter()
    MCPHook(writer, SPAN)._record_error(  # type: ignore[arg-type]
        inner_self=object(), name="t", arguments=None, exc=error,
        request_id="1", started=AT, finished=AT, duration_ms=1,
    )

    (rec,) = writer.records
    assert rec["error"]["message"] == message


@pytest.mark.parametrize(("error", "message"), ERRORS)
def test_ollama_response_records_the_error(error: Exception, message: str) -> None:
    record: dict[str, Any] = {}
    apply_response(record, OllamaAccumulator("ollama.chat"), streamed=True,
                   chunk_count=0, first_ms=None, error=error)

    assert record["error"]["message"] == message


@pytest.mark.parametrize(("error", "message"), ERRORS)
def test_ollama_transport_failure_records_the_error(error: Exception, message: str) -> None:
    from novafabric.capture.hooks._httpx import HttpxHook

    record: dict[str, Any] = {}
    HttpxHook._apply_ollama(record, "ollama.chat", {}, 0, None, error, None, None, None)

    assert record["error"]["message"] == message


@pytest.mark.parametrize(("error", "message"), ERRORS)
def test_adk_tool_seam_records_the_error(
    error: Exception, message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.adapters import _adk_tool_seam as seam

    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    writer = _ListWriter()
    hook = seam.AdkToolHook(writer, SPAN)  # type: ignore[arg-type]
    call = types.SimpleNamespace(
        tool_context=object(), tool_name="t", tool_class="m.T", mutation_class="none",
        function_call_id="c1", arguments={}, qualname="m.T", not_canonical=None,
        long_running=False,
    )
    hook.before(call)  # type: ignore[arg-type]
    hook.on_error(call.tool_context, error)

    (rec,) = writer.records
    assert rec["error"]["message"] == message


@pytest.mark.parametrize(("error", "message"), ERRORS)
def test_adk_run_error_still_finalizes_the_capsule(
    error: Exception, message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.adapters.google_adk import NovaAdkPlugin

    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    plugin = NovaAdkPlugin(data_dir=tmp_path)
    ctx = types.SimpleNamespace(invocation_id="inv-1")

    async def main() -> None:
        await plugin.before_run_callback(invocation_context=ctx)
        await plugin.on_run_error_callback(invocation_context=ctx, error=error)

    asyncio.run(main())

    (manifest,) = tmp_path.rglob("capsule.yaml")
    assert message in manifest.read_text()
