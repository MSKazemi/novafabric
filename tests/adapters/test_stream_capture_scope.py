"""A suspended stream must not collect model calls that are not its own.

A streamed run returns before it runs: its model calls happen while the caller iterates.
The capture therefore has to be in scope for each step of the stream, and only then. These
tests use the real wire hooks, the real capsule writer and the real adapter core; the model
is an in-memory HTTP transport and ``smolagents`` is the repository's stand-in.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from adapters import _fake_smolagents as fake
from novafabric.adapters._capsule import AdapterCapture, begin_capture
from novafabric.adapters._streaming import Closer, guard_async_iterator, guard_iterator
from novafabric.capture.event_recorder import get_current_writer

_flag: contextvars.ContextVar[bool] = contextvars.ContextVar("test_stream_scope", default=False)


@pytest.fixture(autouse=True)
def _forensic(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep request bodies, so each recorded call says who made it."""
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")


def _llm(tag: str) -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={"id": "x", "model": "m",
                  "choices": [{"message": {"role": "assistant", "content": "ok"}}]},
        )
    )
    with httpx.Client(transport=transport) as client:
        client.post(
            "https://api.openai.com/v1/chat/completions",
            json={"model": "m", "messages": [{"role": "user", "content": f"<{tag}>"}]},
        )


def _tags(cap_dir: Path) -> list[str]:
    """Which tagged calls a capsule holds, in order."""
    path = cap_dir / "model-calls.jsonl"
    if not path.exists():
        return []
    found = []
    for line in path.read_text().splitlines():
        text = json.dumps(json.loads(line))
        found += [t for t in ("A1", "A2", "B1", "B2", "own") if f"<{t}>" in text
                  or f"\\u003c{t}\\u003e" in text]
    return found


def _wire(cap_dir: Path) -> str:
    return str(yaml.safe_load((cap_dir / "capsule.yaml").read_text())["metadata"]["wire_capture"])


def _stream(name: str, root: Path) -> tuple[Iterator[str], Path]:
    """A two-call stream on its own capture, wrapped as the adapters wrap one."""
    cap = begin_capture(framework="smolagents", run_name=name, data_dir=root)
    assert isinstance(cap, AdapterCapture)

    def steps() -> Iterator[str]:
        for i in (1, 2):
            _llm(f"{name}{i}")
            yield f"{name}{i}"

    return guard_iterator(steps(), Closer(cap), _flag), cap.cap_dir


def test_interleaved_streams_keep_their_own_calls(tmp_path: Path) -> None:
    a, a_dir = _stream("A", tmp_path)
    b, b_dir = _stream("B", tmp_path)
    next(a)
    next(b)
    list(a)
    list(b)

    assert _tags(a_dir) == ["A1", "A2"]
    assert _tags(b_dir)[:1] == ["B1"]
    assert not {"A1", "A2"} & set(_tags(b_dir))


def test_a_call_between_two_steps_is_not_filed_into_the_other_stream(tmp_path: Path) -> None:
    a, a_dir = _stream("A", tmp_path)
    b, b_dir = _stream("B", tmp_path)
    next(a)
    _llm("own")
    list(a)
    list(b)

    assert "own" not in _tags(b_dir)


def test_a_suspended_stream_leaves_the_callers_context_as_it_found_it(tmp_path: Path) -> None:
    fallback = object()
    before = get_current_writer(fallback)
    stream, _ = _stream("A", tmp_path)
    assert get_current_writer(fallback) is before
    next(stream)
    assert get_current_writer(fallback) is before
    list(stream)


def test_a_stream_consumed_on_another_thread_files_into_its_own_capsule(tmp_path: Path) -> None:
    a, a_dir = _stream("A", tmp_path)
    b, b_dir = _stream("B", tmp_path)
    worker = threading.Thread(target=lambda: list(b))
    worker.start()
    worker.join()
    list(a)

    assert _tags(a_dir) == ["A1", "A2"]
    assert _tags(b_dir) == ["B1", "B2"]


def test_a_failing_stream_keeps_its_calls_and_the_next_run_is_complete(tmp_path: Path) -> None:
    cap = begin_capture(framework="smolagents", run_name="A", data_dir=tmp_path)
    assert isinstance(cap, AdapterCapture)

    def steps() -> Iterator[str]:
        _llm("A1")
        yield "A1"
        raise RuntimeError("model went away")

    stream = guard_iterator(steps(), Closer(cap), _flag)
    with pytest.raises(RuntimeError, match="model went away"):
        list(stream)
    later, later_dir = _stream("B", tmp_path)
    list(later)

    assert _tags(cap.cap_dir) == ["A1"]
    assert yaml.safe_load((cap.cap_dir / "capsule.yaml").read_text())["status"] == "failure"
    assert _tags(later_dir) == ["B1", "B2"]
    assert _wire(later_dir) == "installed"


def test_async_streams_keep_their_own_calls(tmp_path: Path) -> None:
    def make(name: str) -> tuple[AsyncIterator[str], Path]:
        cap = begin_capture(framework="smolagents", run_name=name, data_dir=tmp_path)
        assert isinstance(cap, AdapterCapture)

        async def steps() -> AsyncIterator[str]:
            for i in (1, 2):
                await asyncio.sleep(0)
                _llm(f"{name}{i}")
                yield f"{name}{i}"

        return guard_async_iterator(steps(), Closer(cap), _flag), cap.cap_dir

    async def drive() -> tuple[Path, Path]:
        a, a_dir = make("A")
        b, b_dir = make("B")
        await anext(a)
        await anext(b)
        async for _ in a:
            pass
        async for _ in b:
            pass
        return a_dir, b_dir

    a_dir, b_dir = asyncio.run(drive())

    assert _tags(a_dir) == ["A1", "A2"]
    assert not {"A1", "A2"} & set(_tags(b_dir))


def _agent(name: str, root: Path, on_step: dict[int, Callable[[], Any]] | None = None) -> Any:
    from novafabric.adapters.smolagents import wrap_agent

    extra = on_step or {}

    def step(i: int) -> Callable[..., None]:
        def run(*_args: Any) -> None:
            _llm(f"{name}{i}")
            extra.get(i, lambda: None)()

        return run

    script: list[dict[str, Any]] = [
        {"on_step": step(i), "call": ("noop", {})} for i in (1, 2)
    ]
    script.append({"final": "done"})
    agent = fake.ToolCallingAgent(script, tools={"noop": lambda: "ok"}, name=name)
    return wrap_agent(agent, data_dir=root)


def _capsule_of(root: Path, name: str) -> Path:
    for cap_dir in sorted(p.parent for p in root.glob("*/capsule.yaml")):
        manifest = yaml.safe_load((cap_dir / "capsule.yaml").read_text())
        if manifest["command"] == [f"@smolagents:{name}"]:
            return cap_dir
    raise AssertionError(f"no capsule for {name}")


def test_smolagents_interleaved_streams_keep_their_own_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.install(monkeypatch)
    a = _agent("A", tmp_path).run("t", stream=True)
    b = _agent("B", tmp_path).run("t", stream=True)
    next(a)
    next(b)
    list(a)
    list(b)

    assert _tags(_capsule_of(tmp_path, "A")) == ["A1", "A2"]
    assert not {"A1", "A2"} & set(_tags(_capsule_of(tmp_path, "B")))


def test_a_later_run_keeps_every_call_when_an_earlier_stream_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.install(monkeypatch)
    first = _agent("A", tmp_path).run("t", stream=True)
    next(first)
    _agent("B", tmp_path, {1: first.close}).run("t")

    assert _tags(_capsule_of(tmp_path, "B")) == ["B1", "B2"]
    assert _wire(_capsule_of(tmp_path, "B")) == "scoped-concurrent"


def test_a_later_run_keeps_every_call_when_the_earlier_stream_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reassigning the variable drops the first stream while the second runs."""
    fake.install(monkeypatch)
    stream = _agent("A", tmp_path).run("t", stream=True)
    next(stream)
    stream = _agent("B", tmp_path).run("t", stream=True)
    list(stream)

    assert _tags(_capsule_of(tmp_path, "B")) == ["B1", "B2"]
