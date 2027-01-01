"""A capsule keeps an exception's message only at a payload capture level.

One case per place that writes the run-level ``error`` block itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.adapters import langgraph
from novafabric.adapters._capsule import begin_capture
from novafabric.sdk.agent import agent

TEXT = "the user asked about order 4471"


def _core(data_dir: Path) -> None:
    capture = begin_capture(framework="haystack", run_name="r", data_dir=data_dir)
    capture.fail(ValueError(TEXT))  # type: ignore[union-attr]
    capture.finish()


def _sdk_agent(data_dir: Path) -> None:
    @agent("a", "1", capsule_dir=data_dir)
    def _fail() -> None:
        raise ValueError(TEXT)

    with pytest.raises(ValueError):
        _fail()


def _langgraph(data_dir: Path) -> None:
    class _Graph:
        def invoke(self, input: Any, config: Any = None) -> Any:
            raise ValueError(TEXT)

    with pytest.raises(ValueError):
        langgraph.wrap(_Graph(), data_dir=data_dir).invoke({})


def _google_adk(data_dir: Path) -> None:
    pytest.importorskip("google.adk")
    from novafabric.adapters.google_adk import make_plugin

    plugin = make_plugin(data_dir=data_dir)
    ctx = SimpleNamespace(invocation_id="i1")

    async def _run() -> None:
        await plugin.before_run_callback(invocation_context=ctx)
        await plugin.on_run_error_callback(invocation_context=ctx, error=ValueError(TEXT))

    asyncio.run(_run())


def _openai_agents(data_dir: Path) -> None:
    pytest.importorskip("agents")
    from agents.tracing.span_data import AgentSpanData
    from agents.tracing.spans import SpanError, SpanImpl
    from agents.tracing.traces import TraceImpl

    from novafabric.adapters.openai_agents import NovaCapsuleTracingProcessor

    processor = NovaCapsuleTracingProcessor(data_dir)
    trace = TraceImpl("wf", None, None, None, processor)
    trace.start()
    span = SpanImpl(trace.trace_id, None, None, processor, AgentSpanData(name="a"), None)
    span.start()
    span.set_error(SpanError(message=TEXT, data=None))
    span.finish()
    trace.finish()


#: name -> (run a failing workload, the ``error.type`` its capsule records)
PATHS: dict[str, tuple[Callable[[Path], None], str]] = {
    "adapter-core": (_core, "ValueError"),
    "sdk-agent": (_sdk_agent, "ValueError"),
    "langgraph": (_langgraph, "ValueError"),
    "google-adk": (_google_adk, "ValueError"),
    "openai-agents": (_openai_agents, "AgentRunError"),
}


def _recorded_error(tmp_path: Path, path: str) -> dict[str, Any]:
    PATHS[path][0](tmp_path)
    manifest = yaml.safe_load(next(tmp_path.glob("*/capsule.yaml")).read_text())
    error: dict[str, Any] = manifest["error"]
    return error


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("level", [None, "minimal", "standard"])
def test_below_forensic_only_the_type_is_recorded(
    level: str | None, path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if level is None:
        monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    else:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    error = _recorded_error(tmp_path, path)
    assert error["type"] == PATHS[path][1]
    assert error["message"] == "(not recorded at this capture level)"
    for written in tmp_path.rglob("*"):
        if written.is_file():
            assert TEXT.encode() not in written.read_bytes(), written.name


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("level", ["forensic", "air_gapped"])
def test_at_a_payload_level_the_message_is_recorded(
    level: str, path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    assert _recorded_error(tmp_path, path)["message"] == TEXT


@pytest.mark.parametrize("path", ["adapter-core", "sdk-agent", "langgraph"])
def test_a_very_long_message_is_cut_and_says_so(
    path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A response body quoted by an exception would put the manifest past what readers open."""
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    text = "order line " * 2_000
    monkeypatch.setitem(globals(), "TEXT", text)
    assert _recorded_error(tmp_path, path)["message"] == (
        text[:8_000] + " [cut from 22000 characters]"
    )
