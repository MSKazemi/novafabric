"""LangGraph ``batch`` / ``abatch`` / ``*_as_completed`` / ``astream_events``.

The fake copies LangChain ``Runnable``: these methods call the graph's own
``invoke`` / ``ainvoke`` / ``astream``, in threads that copy the context.
"""
from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.adapters.langgraph import _WrappedGraph


def _manifests(data_dir: Path) -> list[dict[str, Any]]:
    return [yaml.safe_load(p.read_text()) for p in sorted(data_dir.rglob("capsule.yaml"))]


class _Graph:
    def invoke(self, input: Any, config: Any = None) -> Any:
        if input == "bad":
            raise ValueError("node failed")
        return {"out": input}

    async def ainvoke(self, input: Any, config: Any = None) -> Any:
        return self.invoke(input, config)

    def _one(self, input: Any, return_exceptions: bool) -> Any:
        try:
            return self.invoke(input)
        except ValueError as exc:
            if not return_exceptions:
                raise
            return exc

    def batch(self, inputs: list[Any], config: Any = None, *,
              return_exceptions: bool = False) -> list[Any]:
        with ThreadPoolExecutor() as pool:
            futures = [
                pool.submit(contextvars.copy_context().run, self._one, i, return_exceptions)
                for i in inputs
            ]
            return [f.result() for f in futures]

    async def abatch(self, inputs: list[Any], config: Any = None, *,
                     return_exceptions: bool = False) -> list[Any]:
        return self.batch(inputs, return_exceptions=return_exceptions)

    def batch_as_completed(self, inputs: list[Any], config: Any = None, *,
                           return_exceptions: bool = False) -> Iterator[Any]:
        for index, item in enumerate(inputs):
            yield index, self._one(item, return_exceptions)

    async def abatch_as_completed(self, inputs: list[Any], config: Any = None, *,
                                  return_exceptions: bool = False) -> AsyncIterator[Any]:
        for pair in self.batch_as_completed(inputs, return_exceptions=return_exceptions):
            yield pair

    async def astream_events(self, input: Any, config: Any = None, *,
                             version: str = "v2") -> AsyncIterator[Any]:
        yield {"event": "on_chain_start"}
        yield {"event": "on_chain_end", "data": await self.ainvoke(input)}


def _wrap(data_dir: Path, inner: Any = None) -> _WrappedGraph:
    return _WrappedGraph(inner or _Graph(), "g", data_dir, {"framework": "langgraph"})


async def _drain(stream: AsyncIterator[Any]) -> list[Any]:
    return [item async for item in stream]


_CALLS = {
    "batch": lambda g, inputs, **kw: g.batch(inputs, **kw),
    "abatch": lambda g, inputs, **kw: asyncio.run(g.abatch(inputs, **kw)),
    "batch_as_completed": lambda g, inputs, **kw: list(g.batch_as_completed(inputs, **kw)),
    "abatch_as_completed": lambda g, inputs, **kw: asyncio.run(
        _drain(g.abatch_as_completed(inputs, **kw))
    ),
}


@pytest.mark.parametrize("method", sorted(_CALLS))
def test_batch_writes_one_capsule(tmp_path: Path, method: str) -> None:
    call = _CALLS[method]

    assert call(_wrap(tmp_path), ["a", "b"]) == call(_Graph(), ["a", "b"])

    assert [m["status"] for m in _manifests(tmp_path)] == ["success"]


@pytest.mark.parametrize("method", sorted(_CALLS))
def test_batch_failure_is_recorded_and_raised(tmp_path: Path, method: str) -> None:
    with pytest.raises(ValueError, match="node failed"):
        _CALLS[method](_wrap(tmp_path), ["a", "bad"])

    (manifest,) = _manifests(tmp_path)
    assert manifest["status"] == "failure"
    assert manifest["error"]["type"] == "ValueError"


@pytest.mark.parametrize("method", sorted(_CALLS))
def test_returned_exception_is_a_failed_run(tmp_path: Path, method: str) -> None:
    result = _CALLS[method](_wrap(tmp_path), ["a", "bad"], return_exceptions=True)

    last = result[1][1] if method.endswith("completed") else result[1]
    assert isinstance(last, ValueError)
    assert [m["status"] for m in _manifests(tmp_path)] == ["failure"]


def test_astream_events_writes_one_capsule(tmp_path: Path) -> None:
    events = asyncio.run(_drain(_wrap(tmp_path).astream_events("a", version="v2")))

    assert [e["event"] for e in events] == ["on_chain_start", "on_chain_end"]
    assert [m["status"] for m in _manifests(tmp_path)] == ["success"]


def test_astream_events_failure_is_recorded_and_raised(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="node failed"):
        asyncio.run(_drain(_wrap(tmp_path).astream_events("bad")))

    assert [m["status"] for m in _manifests(tmp_path)] == ["failure"]


def test_batch_inside_a_wrapped_run_opens_no_second_capsule(tmp_path: Path) -> None:
    inner = _wrap(tmp_path)

    class _Outer(_Graph):
        def invoke(self, input: Any, config: Any = None) -> Any:
            return inner.batch([input])

    assert _wrap(tmp_path, _Outer()).invoke("a") == [{"out": "a"}]
    assert len(_manifests(tmp_path)) == 1


def test_real_langgraph(tmp_path: Path) -> None:
    graph_module = pytest.importorskip("langgraph.graph")
    builder = graph_module.StateGraph(dict)
    builder.add_node("node", lambda state: {"x": state["x"] + 1})
    builder.add_edge(graph_module.START, "node")
    graph = builder.compile()
    wrapped = _wrap(tmp_path, graph)
    inputs = [{"x": 1}, {"x": 2}]

    for method, call in _CALLS.items():
        assert sorted(call(wrapped, inputs), key=repr) == sorted(
            call(graph, inputs), key=repr
        ), method
    events = asyncio.run(_drain(wrapped.astream_events(inputs[0], version="v2")))

    assert events[-1]["event"] == "on_chain_end"
    assert [m["status"] for m in _manifests(tmp_path)] == ["success"] * 5
