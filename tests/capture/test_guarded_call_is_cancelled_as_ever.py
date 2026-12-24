"""A cancelled or timed-out call ends under capture as it does without it.

The hooks await an async call through a guard. It passed the cancellation on while it was
still handling it, so the next exception inside the call got it as its context. anyio, which
opens the connections of ``httpx``, then took the workload's cancellation for its own,
swallowed it, and the call went on: a timeout while connecting surfaced as a ``ValueError``.
"""
from __future__ import annotations

import asyncio
import gc
import sys
import types
import weakref
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import anyio
import pytest

from novafabric.capture.hooks._lifecycle import abandonment_safe
from novafabric.sdk.agent import agent


async def _connect() -> str:
    """The shape of ``anyio.connect_tcp``: child tasks, and a scope with a deadline."""
    async with anyio.create_task_group() as attempts:
        attempts.start_soon(anyio.sleep, 30)
        with anyio.move_on_after(30):
            await anyio.Event().wait()
    return "went on after the cancellation"


def test_a_cancelled_call_is_cancelled() -> None:
    async def go() -> None:
        task = asyncio.create_task(abandonment_safe(_connect)())
        await asyncio.sleep(0.05)
        task.cancel()
        await task

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())


def test_a_timeout_around_a_call_is_a_timeout() -> None:
    async def go() -> str:
        return await asyncio.wait_for(abandonment_safe(_connect)(), 0.05)

    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(go())


def test_the_call_sees_no_exception_but_its_own() -> None:
    seen: list[Any] = []

    async def call() -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            pass
        seen.append(sys.exc_info()[1])
        raise LookupError("its own")

    async def go() -> None:
        task = asyncio.create_task(abandonment_safe(call)())
        await asyncio.sleep(0.05)
        task.cancel()
        await task

    with pytest.raises(LookupError) as raised:
        asyncio.run(go())
    assert seen == [None]
    assert raised.value.__context__ is None


def test_the_guard_does_not_keep_an_exception_alive() -> None:
    class Failure(Exception):
        pass

    @types.coroutine
    def suspend() -> Any:
        yield

    async def call() -> None:
        await suspend()

    def fail() -> weakref.ref[Failure]:
        running = abandonment_safe(call)()
        running.send(None)
        try:
            running.throw(Failure())
        except Failure as exc:
            return weakref.ref(exc)
        raise AssertionError("the call did not fail")

    gc.disable()
    try:
        assert fail()() is None
    finally:
        gc.enable()


def test_an_agent_generator_sees_no_exception_but_its_own(tmp_path: Path) -> None:
    """The same for an exception thrown into an async generator under ``@agent``."""
    seen: list[Any] = []

    @agent(name="a", version="1", capsule_dir=tmp_path)
    async def steps() -> AsyncIterator[int]:
        try:
            yield 1
        except ValueError:
            pass
        seen.append(sys.exc_info()[1])
        raise LookupError("its own")

    async def go() -> None:
        running = steps()
        await anext(running)
        await running.athrow(ValueError("thrown in"))  # type: ignore[attr-defined]

    with pytest.raises(LookupError) as raised:
        asyncio.run(go())
    assert seen == [None]
    assert raised.value.__context__ is None
