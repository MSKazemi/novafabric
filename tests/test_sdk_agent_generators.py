"""``@agent`` on a generator function: the capture covers the iteration.

Calling a generator function runs none of its body, so the capsule was
finalised (and the hooks removed) before any agent code ran and recorded
``success`` even when the iteration later raised.
"""
from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from _sdk_capsule import only_capsule

from novafabric.capture import record
from novafabric.sdk.agent import agent


def _manifest(root: Path) -> dict[str, Any]:
    loaded = yaml.safe_load((only_capsule(root) / "capsule.yaml").read_text())
    assert isinstance(loaded, dict)
    return loaded


def _tool_names(root: Path) -> list[str]:
    return (only_capsule(root) / "tool-calls.jsonl").read_text().splitlines()


@record.tool
def _step(n: int) -> int:
    return n


def test_generator_agent_captures_the_iteration(tmp_path: Path) -> None:
    root = tmp_path / "caps"

    @agent(name="streams", version="1.0", capsule_dir=root)
    def streams() -> Iterator[int]:
        sent = yield _step(1)
        yield _step(sent)
        return 7

    def drive() -> Iterator[int]:
        assert (yield from streams()) == 7

    assert inspect.isgeneratorfunction(streams)
    gen = drive()
    assert next(gen) == 1
    assert gen.send(2) == 2
    with pytest.raises(StopIteration):
        next(gen)
    assert _manifest(root)["status"] == "success"
    assert len(_tool_names(root)) == 2


def test_generator_agent_records_a_failure_raised_while_iterating(tmp_path: Path) -> None:
    root = tmp_path / "caps"

    @agent(name="breaks", version="1.0", capsule_dir=root)
    def breaks() -> Iterator[int]:
        yield 1
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        list(breaks())
    manifest = _manifest(root)
    assert (manifest["status"], manifest["exit_code"]) == ("failure", 1)
    assert manifest["error"]["type"] == "RuntimeError"


def test_a_generator_closed_early_is_not_a_failure(tmp_path: Path) -> None:
    root = tmp_path / "caps"

    @agent(name="partial", version="1.0", capsule_dir=root)
    def partial() -> Iterator[int]:
        yield 1
        yield 2

    gen = partial()
    next(gen)
    gen.close()
    assert _manifest(root)["status"] == "success"


def test_async_generator_agent_captures_the_iteration(tmp_path: Path) -> None:
    root = tmp_path / "caps"

    @agent(name="astreams", version="1.0", capsule_dir=root)
    async def astreams() -> AsyncIterator[int]:
        await asyncio.sleep(0)
        sent = yield _step(1)
        try:
            yield _step(sent)
        except KeyError:
            yield _step(3)
        raise RuntimeError("late")

    async def drive() -> None:
        gen = astreams()
        assert await gen.__anext__() == 1
        assert await gen.asend(2) == 2
        assert await gen.athrow(KeyError("x")) == 3
        await gen.__anext__()

    assert inspect.isasyncgenfunction(astreams)
    with pytest.raises(RuntimeError, match="late"):
        asyncio.run(drive())
    assert _manifest(root)["status"] == "failure"
    assert len(_tool_names(root)) == 3


@pytest.mark.parametrize("close", [True, False])
def test_async_generator_agent_finishes_as_success(tmp_path: Path, close: bool) -> None:
    root = tmp_path / "caps"
    closed: list[bool] = []

    @agent(name="adone", version="1.0", capsule_dir=root)
    async def adone() -> AsyncIterator[int]:
        try:
            yield 1
        finally:
            closed.append(True)

    async def drive() -> None:
        gen = adone()
        assert await gen.__anext__() == 1
        if close:
            await gen.aclose()
        else:
            with pytest.raises(StopAsyncIteration):
                await gen.__anext__()

    asyncio.run(drive())
    assert closed == [True]
    assert _manifest(root)["status"] == "success"
