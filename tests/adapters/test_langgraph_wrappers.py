"""LangGraph runs started through ``with_config`` / ``with_retry`` wrappers,
``astream_log`` and ``transform`` — one capsule each, with the real outcome.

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


def test_a_derived_runnable_still_composes(tmp_path: Path) -> None:
    derived = _wrap(tmp_path).with_config({"tags": ["t"]})
    assert (derived | (lambda state: state["x"])).invoke({"x": 0}) == 1
    assert ((lambda x: {"x": x}) | derived).invoke(0) == {"x": 1}
