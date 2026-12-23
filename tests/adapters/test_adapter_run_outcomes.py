"""A cancelled, undigestable or generator-driven run is captured as what it was.

Each framework is a stand-in object, so no framework has to be installed:

* OpenAI Agents — the SDK ends the trace while the ``CancelledError`` is still
  unwinding and puts no error on any span, so the capsule said ``success``.
* LangGraph — the StateTransition digests falls back to ``repr(state)``; a state
  whose ``repr`` raises made a working graph raise.
* Haystack — ``AsyncPipeline.run_async_generator`` is its own public entry point
  and wrote no capsule.
"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import yaml

from novafabric.adapters.haystack import wrap_pipeline
from novafabric.adapters.langgraph import _WrappedGraph
from novafabric.adapters.openai_agents import NovaCapsuleTracingProcessor


def _manifests(data_dir: Path) -> list[dict[str, Any]]:
    return [yaml.safe_load(p.read_text()) for p in sorted(data_dir.rglob("capsule.yaml"))]


@contextlib.contextmanager
def _trace(processor: NovaCapsuleTracingProcessor, trace_id: str) -> Iterator[None]:
    """What ``agents.trace()`` does: end the trace however the block is left."""
    trace = SimpleNamespace(trace_id=trace_id, name=trace_id)
    processor.on_trace_start(trace)
    try:
        yield
    finally:
        processor.on_trace_end(trace)


def test_cancelled_agent_run_is_not_a_success(tmp_path: Path) -> None:
    processor = NovaCapsuleTracingProcessor(tmp_path)

    async def run() -> None:
        with _trace(processor, "slow"):
            await asyncio.sleep(30)

    async def main() -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(run(), 0.05)

    asyncio.run(main())

    (manifest,) = _manifests(tmp_path)
    assert (manifest["status"], manifest["exit_code"]) == ("partial", 0)
    assert manifest["metadata"]["partial_reason"] == "cancelled"


def test_agent_run_inside_a_cancellation_handler_is_a_success(tmp_path: Path) -> None:
    """The ``CancelledError`` being handled around the run is not the run's own."""
    processor = NovaCapsuleTracingProcessor(tmp_path)

    try:
        raise asyncio.CancelledError
    except asyncio.CancelledError:
        with _trace(processor, "cleanup"):
            pass

    (manifest,) = _manifests(tmp_path)
    assert manifest["status"] == "success"
    assert "partial_reason" not in manifest["metadata"]


class _Detached:
    def __repr__(self) -> str:
        raise RuntimeError("detached object")


class _Graph:
    def invoke(self, input: Any, config: Any = None) -> Any:
        return {"x": _Detached()}

    def stream(self, input: Any, config: Any = None) -> Iterator[Any]:
        yield {"node": {"x": _Detached()}}


def test_langgraph_state_that_cannot_be_digested_does_not_break_the_graph(
    tmp_path: Path,
) -> None:
    graph = _WrappedGraph(_Graph(), "g", tmp_path, {"framework": "langgraph"})

    assert set(graph.invoke({"x": 1})) == {"x"}  # the result cannot be digested
    assert set(graph.invoke({"x": _Detached()})) == {"x"}  # nor the input
    assert len(list(graph.stream({"x": 1}))) == 1  # nor a chunk

    manifests = _manifests(tmp_path)
    assert [m["status"] for m in manifests] == ["success"] * 3
    health = [p.read_text() for p in tmp_path.rglob("capture-health.json")]
    assert len(health) == 3 and all("state_transitions.jsonl" in text for text in health)


class _AsyncPipeline:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def run_async_generator(self, data: Any) -> AsyncIterator[Any]:
        yield {"retriever": data}
        if self.fail:
            raise ValueError("component failed")
        yield {"llm": "answer"}

    async def run_async(self, data: Any) -> Any:
        return [partial async for partial in self.run_async_generator(data)]


def _haystack(tmp_path: Path, **kwargs: Any) -> Any:
    with patch("novafabric.adapters.haystack.require"):
        return wrap_pipeline(_AsyncPipeline(**kwargs), data_dir=tmp_path)


def test_haystack_generator_run_writes_one_capsule(tmp_path: Path) -> None:
    pipeline = _haystack(tmp_path)

    async def main() -> int:
        return len([partial async for partial in pipeline.run_async_generator({})])

    assert asyncio.run(main()) == 2
    (manifest,) = _manifests(tmp_path)
    assert manifest["status"] == "success"
    assert manifest["metadata"]["entry_point"] == "run_async_generator"


def test_haystack_generator_failure_is_recorded_and_propagates(tmp_path: Path) -> None:
    pipeline = _haystack(tmp_path, fail=True)

    async def main() -> str:
        try:
            async for _ in pipeline.run_async_generator({}):
                pass
        except ValueError as exc:
            return str(exc)
        return ""

    assert asyncio.run(main()) == "component failed"
    (manifest,) = _manifests(tmp_path)
    assert (manifest["status"], manifest["error"]["type"]) == ("failure", "ValueError")


def test_haystack_run_async_stays_one_capsule(tmp_path: Path) -> None:
    pipeline = _haystack(tmp_path)

    asyncio.run(pipeline.run_async({}))

    (manifest,) = _manifests(tmp_path)
    assert manifest["metadata"]["entry_point"] == "run_async"
