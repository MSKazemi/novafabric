"""``@agent`` around work that runs after the decorated call has returned."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from novafabric.sdk import agent


def _statuses(store: Path) -> list[str]:
    return [
        yaml.safe_load(manifest.read_text())["status"]
        for manifest in store.glob("*/capsule.yaml")
    ]


def _plain_decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return fn(*args, **kwargs)

    return wrapper


def test_coroutine_behind_a_plain_decorator_is_recorded_as_it_ends(tmp_path: Path) -> None:
    @_plain_decorator
    async def work(fail: bool) -> int:
        if fail:
            raise ValueError("boom")
        return 7

    ok = agent("a", "1", capsule_dir=tmp_path / "ok")(work)
    bad = agent("a", "1", capsule_dir=tmp_path / "bad")(work)

    assert asyncio.run(ok(False)) == 7
    with pytest.raises(ValueError, match="boom"):
        asyncio.run(bad(True))

    assert _statuses(tmp_path / "ok") == ["success"]
    assert _statuses(tmp_path / "bad") == ["failure"]


def test_async_callable_object_failure_is_recorded(tmp_path: Path) -> None:
    class Work:
        async def __call__(self) -> None:
            raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        asyncio.run(agent("a", "1", capsule_dir=tmp_path)(Work())())

    assert _statuses(tmp_path) == ["failure"]


def test_suspended_generators_leave_the_callers_span_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = TracerProvider()
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)

    @agent("g", "1")
    def numbers() -> Any:
        yield trace.get_current_span()
        yield trace.get_current_span()

    @agent("g", "1")
    async def letters() -> Any:
        yield trace.get_current_span()

    async def consume() -> None:
        outside = trace.get_current_span()
        stream = letters()
        inside = await stream.__anext__()
        assert inside.is_recording()
        assert trace.get_current_span() is outside
        await stream.aclose()
        assert not inside.is_recording()

    before = trace.get_current_span()
    first, second = numbers(), numbers()
    inside_first = next(first)
    assert trace.get_current_span() is before
    inside_second = next(second)
    assert inside_first is not inside_second
    assert next(first) is inside_first
    list(first)
    list(second)
    assert trace.get_current_span() is before
    assert not inside_first.is_recording() and not inside_second.is_recording()
    asyncio.run(consume())


@pytest.mark.parametrize(("done", "state"), [(False, "scoped-truncated"), (True, None)])
def test_a_returned_future_that_still_runs_marks_the_capsule(
    done: bool, state: str | None, tmp_path: Path
) -> None:
    async def main() -> None:
        future: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        if done:
            future.set_result(7)

        @agent("a", "1", capsule_dir=tmp_path)
        def work() -> asyncio.Future[int]:
            return future

        returned = work()

        assert returned is future  # what the caller receives is not replaced
        if not done:
            future.set_result(7)
        assert await returned == 7

    asyncio.run(main())

    [manifest] = tmp_path.glob("*/capsule.yaml")
    metadata = yaml.safe_load(manifest.read_text()).get("metadata", {})
    assert metadata.get("wire_capture") == state
