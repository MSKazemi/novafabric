"""LangGraph runs started through ``with_config`` / ``with_retry`` wrappers,
``|`` and friends, ``add_node``, the v3 run object, ``astream_log`` and
``transform`` — one capsule each, with the real outcome. A paused run is
``partial`` / ``interrupted``.

Runs against the real package and skips when it is absent.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, TypedDict

import pytest
import yaml

pytest.importorskip("langgraph.graph")


class _State(TypedDict):
    x: int


def _graph(failures: int = 0) -> Any:
    """A one-node graph that raises on its first *failures* runs."""
    from langgraph.graph import END, START, StateGraph

    left = [failures]

    def node(state: _State) -> dict:
        if left[0]:
            left[0] -= 1
            raise ValueError("node failed")
        return {"x": state["x"] + 1}

    builder = StateGraph(_State)
    builder.add_node("node", node)
    builder.add_edge(START, "node")
    builder.add_edge("node", END)
    return builder.compile()


def _wrap(tmp_path: Path, failures: int = 0) -> Any:
    from novafabric.adapters.langgraph import wrap

    return wrap(_graph(failures), data_dir=tmp_path)


def _statuses(tmp_path: Path) -> list[str]:
    return [yaml.safe_load(p.read_text())["status"] for p in tmp_path.glob("*/capsule.yaml")]


def _retry(graph: Any) -> Any:
    return graph.with_retry(stop_after_attempt=2, wait_exponential_jitter=False)


async def _adrain(stream: AsyncIterator[Any]) -> None:
    async for _ in stream:
        pass


async def _aitems() -> AsyncIterator[dict]:
    yield {"x": 0}


_RUNS = {
    "with_config": lambda g: g.with_config({"tags": ["t"]}).invoke({"x": 0}),
    "with_config_stream": lambda g: list(g.with_config({"tags": ["t"]}).stream({"x": 0})),
    "with_retry": lambda g: _retry(g).invoke({"x": 0}),
    "with_retry_ainvoke": lambda g: asyncio.run(_retry(g).ainvoke({"x": 0})),
    "with_fallbacks": lambda g: g.with_fallbacks([_graph(1)]).invoke({"x": 0}),
    "with_types": lambda g: g.with_types(input_type=_State).invoke({"x": 0}),
    "with_listeners": lambda g: g.with_listeners(on_end=lambda run: None).invoke({"x": 0}),
    "with_alisteners": lambda g: asyncio.run(g.with_alisteners().ainvoke({"x": 0})),
    "bind": lambda g: g.bind().invoke({"x": 0}),
    "copy": lambda g: g.copy().invoke({"x": 0}),
    "chained": lambda g: _retry(g.with_config({"tags": ["t"]})).invoke({"x": 0}),
    "astream_log": lambda g: asyncio.run(_adrain(g.astream_log({"x": 0}))),
    "transform": lambda g: list(g.transform(iter([{"x": 0}]))),
    "atransform": lambda g: asyncio.run(_adrain(g.atransform(_aitems()))),
}


@pytest.mark.parametrize("how", sorted(_RUNS))
def test_one_capsule_for_a_successful_run(tmp_path: Path, how: str) -> None:
    _RUNS[how](_wrap(tmp_path))
    assert _statuses(tmp_path) == ["success"]


@pytest.mark.parametrize("how", ["with_config", "with_types", "astream_log", "transform"])
def test_one_failure_capsule_when_the_run_raises(tmp_path: Path, how: str) -> None:
    with pytest.raises(ValueError, match="node failed"):
        _RUNS[how](_wrap(tmp_path, failures=1))
    assert _statuses(tmp_path) == ["failure"]


@pytest.mark.parametrize(("failures", "status"), [(1, "success"), (2, "failure")])
def test_retried_attempts_share_one_capsule(tmp_path: Path, failures: int, status: str) -> None:
    run = _retry(_wrap(tmp_path, failures=failures))
    if status == "failure":
        with pytest.raises(ValueError):
            run.invoke({"x": 0})
    else:
        assert run.invoke({"x": 0}) == {"x": 1}
    assert _statuses(tmp_path) == [status]


def _parent(node: Any, **compile_kwargs: Any) -> Any:
    from langgraph.graph import START, StateGraph

    builder = StateGraph(_State)
    builder.add_node("sub", node)
    builder.add_edge(START, "sub")
    return builder.compile(**compile_kwargs)


async def _av3(graph: Any) -> Any:
    run = await graph.astream_events({"x": 0}, version="v3")
    return await run.output()


_COMPOSED = {
    "pipe": lambda g: (g | (lambda state: state)).invoke({"x": 0}),
    "rpipe": lambda g: ((lambda x: {"x": x}) | g).invoke(0),
    "pipe_stream": lambda g: list((g | (lambda state: state)).stream({"x": 0})),
    "pick": lambda g: g.pick("x").invoke({"x": 0}),
    "assign": lambda g: g.assign(y=lambda state: 1).invoke({"x": 0}),
    "map": lambda g: g.map().invoke([{"x": 0}, {"x": 0}]),
    "as_tool": lambda g: g.as_tool().invoke({"x": 0}),
    "stream_events_v3": lambda g: g.stream_events({"x": 0}, version="v3").output,
    "astream_events_v3": lambda g: asyncio.run(_av3(g)),
    "add_node": lambda g: _parent(g).invoke({"x": 0}),
    "add_node_derived": lambda g: _parent(g.with_config(tags=["t"])).invoke({"x": 0}),
    "add_node_retry": lambda g: _parent(_retry(g)).invoke({"x": 0}),
}


@pytest.mark.parametrize("how", sorted(_COMPOSED))
@pytest.mark.parametrize(("failures", "status"), [(0, "success"), (9, "failure")])
def test_composed_runs_are_captured_once(
    tmp_path: Path, how: str, failures: int, status: str
) -> None:
    graph = _wrap(tmp_path, failures=failures)
    if failures:
        with pytest.raises(ValueError, match="node failed"):
            _COMPOSED[how](graph)
    else:
        _COMPOSED[how](graph)
    assert _statuses(tmp_path) == [status]


def _pausing() -> Any:
    from langgraph.graph import START, StateGraph
    from langgraph.types import interrupt

    builder = StateGraph(_State)
    builder.add_node("ask", lambda state: {"x": interrupt("ok?")})
    builder.add_edge(START, "ask")
    return builder


def _thread() -> dict:
    return {"configurable": {"thread_id": "1"}}


_PAUSED = {
    "invoke": lambda g: g.invoke({"x": 0}, _thread()),
    "invoke_v2": lambda g: g.invoke({"x": 0}, _thread(), version="v2"),
    "custom_mode": lambda g: list(g.stream({"x": 0}, _thread(), stream_mode="custom")),
    "break_at_the_pause": lambda g: next(
        c for c in g.stream({"x": 0}, _thread()) if "__interrupt__" in c
    ),
    "astream_events": lambda g: asyncio.run(
        _adrain(g.astream_events({"x": 0}, _thread(), version="v2"))
    ),
    "with_retry": lambda g: _retry(g).invoke({"x": 0}, _thread()),
    "stream_events_v3": lambda g: g.stream_events({"x": 0}, _thread(), version="v3").output,
}


@pytest.mark.parametrize("how", sorted(_PAUSED))
def test_a_paused_run_is_partial(tmp_path: Path, how: str) -> None:
    from langgraph.checkpoint.memory import InMemorySaver

    from novafabric.adapters.langgraph import wrap

    graph = wrap(_pausing().compile(checkpointer=InMemorySaver()), data_dir=tmp_path)
    _PAUSED[how](graph)
    (manifest,) = [yaml.safe_load(p.read_text()) for p in tmp_path.glob("*/capsule.yaml")]
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "interrupted"


@pytest.mark.parametrize("derived", [False, True])
def test_a_wrapped_subgraph_pauses_and_resumes_like_the_raw_one(
    tmp_path: Path, derived: bool
) -> None:
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command

    from novafabric.adapters.langgraph import wrap

    node = wrap(_pausing().compile(), data_dir=tmp_path)
    if derived:
        node = node.with_config(tags=["t"])
    parent = _parent(node, checkpointer=InMemorySaver())
    parent.invoke({"x": 0}, _thread())
    assert _statuses(tmp_path) == ["partial"]
    assert parent.get_state(_thread(), subgraphs=True).tasks[0].state is not None
    assert "sub:ask" in parent.get_graph(xray=True).nodes
    assert parent.invoke(Command(resume=5), _thread()) == {"x": 5}


def test_the_callers_callbacks_still_run(tmp_path: Path) -> None:
    from langchain_core.callbacks import BaseCallbackHandler

    started: list[str] = []

    class Handler(BaseCallbackHandler):
        def on_chain_start(self, *args: Any, **kwargs: Any) -> None:
            started.append("x")

    _wrap(tmp_path).with_config(callbacks=[Handler()]).invoke({"x": 0})
    bound = len(started)
    _wrap(tmp_path).invoke({"x": 0}, {"callbacks": [Handler()]})
    assert bound and len(started) == 2 * bound


def test_public_attributes_are_the_inner_graphs(tmp_path: Path) -> None:
    from langchain_core.runnables import Runnable

    from novafabric.adapters.langgraph import wrap

    raw = _graph()
    wrapped = wrap(raw, data_dir=tmp_path)
    for name in ("name", "nodes", "checkpointer", "builder", "InputType", "config_specs"):
        assert getattr(wrapped, name) == getattr(raw, name), name
    for name in ("get_name", "get_graph", "get_input_jsonschema", "get_state"):
        assert getattr(wrapped, name).__self__ is raw, name
    assert isinstance(wrapped, Runnable)
