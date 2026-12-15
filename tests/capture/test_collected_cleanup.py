"""Code the garbage collector runs belongs to nobody who happens to be interrupted.

A dropped run or call is cleaned up in whatever context the collection started in, which can be
another run's. Every test here goes through a real collection: nothing closes a coroutine by
hand, because that fixes the order in which the pieces are finalised.
"""

from __future__ import annotations

import asyncio
import contextvars
import gc
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from capture.test_hook_lifecycle import (
    _URL,
    _capsules,
    _capture,
    _dying_stream,
    _llm,
    _records,
    _Running,
    _tags,
    _unattributed,
    _wire,
)
from novafabric.adapters import _entry_points
from novafabric.adapters._streaming import GuardedAsyncContext
from novafabric.capture import _locks, hooks
from novafabric.capture import event_recorder as er
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import _lifecycle
from novafabric.capture.hooks._sdk_streams import CaptureBinding


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    monkeypatch.delenv(hooks.STRICT_ENV_VAR, raising=False)
    hooks.uninstall_all()
    gc.collect()
    gc.disable()  # only the collections a test asks for
    yield
    gc.enable()
    assert _locks.drain_deferred(10.0)
    hooks.uninstall_all()


async def _wait_for_ever() -> None:
    await asyncio.get_running_loop().create_future()


def _drop_pending(start: Callable[[], Any], context: contextvars.Context) -> None:
    """Leave *start*'s coroutine pending on a loop that is then closed and forgotten."""
    loop = asyncio.new_event_loop()
    task = loop.create_task(start(), context=context)
    loop.run_until_complete(asyncio.sleep(0.01))
    del task
    loop.close()


def _collect_inside_b(tmp_path: Path) -> Any:
    b = _Running(tmp_path / "b", "B")
    b.context.run(gc.collect)
    b.call("B-own")
    b.finish()
    return b


# --------------------------------------------------------------------------- #
# the two shapes that filed one run into another, in both finalisation orders
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("order", ["outer-first", "inner-first"])
def test_a_dropped_entry_point_run_files_nothing_into_the_run_that_collects_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    if order == "inner-first":
        real = _entry_points.begin_capture

        def begin(**kwargs: Any) -> Any:
            cap = real(**kwargs)
            gc.collect(0)  # the outer coroutine ages a generation: it is finalised last
            return cap

        monkeypatch.setattr(_entry_points, "begin_capture", begin)

    async def body() -> None:
        try:
            await _wait_for_ever()
        finally:
            _llm("A-cleanup")

    run = _entry_points._wrapper(
        body, framework="x", entry_point="run", run_name="A", data_dir=tmp_path / "a",
        in_flight=contextvars.ContextVar("in_flight", default=False))
    _drop_pending(run, contextvars.Context())
    b = _collect_inside_b(tmp_path)
    (a,) = _capsules(tmp_path / "a")
    assert _tags(b.dir) == ["B-own"]
    assert _tags(a) == []
    assert _wire(a) == "scoped-truncated"


@pytest.mark.parametrize("guard", ["guarded", "unguarded"])
def test_a_dropped_http_call_does_not_put_its_request_into_the_run_that_collects_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, guard: str
) -> None:
    if guard == "unguarded":
        # What happens when the collector reaches the call's own coroutine first: the
        # guard never sees it. That order cannot be asked for, so the guard is taken out.
        async def straight_through(coroutine: Any) -> Any:
            return await coroutine

        monkeypatch.setattr(_lifecycle, "_guard_abandonment", straight_through)

    async def handler(_request: Any) -> None:
        await _wait_for_ever()

    a = None

    async def run_a() -> None:
        nonlocal a
        a = _capture(tmp_path / "a", "A")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await client.post(_URL, json={"model": "m", "messages": [
                {"role": "user", "content": "tag:A-pending;"}]})

    _drop_pending(run_a, contextvars.Context())
    b = _collect_inside_b(tmp_path)
    assert a is not None
    assert _tags(b.dir) == ["B-own"]
    assert len(_records(b.dir, "network_events.jsonl")) == 1
    a.finish()
    assert _wire(a.cap_dir) == "scoped-truncated"


# --------------------------------------------------------------------------- #
# the application's own cleanup, which no guard of capture's surrounds
# --------------------------------------------------------------------------- #


class _Context:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: Any) -> bool:
        return False


def _async_with_body(tmp_path: Path) -> None:
    async def run() -> None:
        async with GuardedAsyncContext(
            _Context(), begin=lambda: _capture(tmp_path / "a", "A"),
            in_flight=contextvars.ContextVar("in_flight", default=False),
            settle=lambda _value: None,
        ):
            try:
                await _wait_for_ever()
            finally:
                _llm("A-cleanup")

    _drop_pending(run, contextvars.Context())


def _del_method(tmp_path: Path) -> None:
    class _Says:
        def __del__(self) -> None:
            _llm("A-cleanup")

    cycle: list[Any] = [_Says()]
    cycle.append(cycle)


def _generator(tmp_path: Path) -> None:
    def steps() -> Any:
        try:
            yield
        finally:
            _llm("A-cleanup")

    generator = steps()
    next(generator)
    cycle: list[Any] = [generator]
    cycle.append(cycle)


def _new_thread(tmp_path: Path) -> None:
    import threading

    class _Starts:
        def __del__(self) -> None:
            thread = threading.Thread(target=_llm, args=("A-cleanup",))
            thread.start()
            thread.join(10.0)

    cycle: list[Any] = [_Starts()]
    cycle.append(cycle)


@pytest.mark.parametrize(
    "drop", [_async_with_body, _del_method, _generator, _new_thread],
    ids=["async-with-body", "del", "generator", "thread-from-del"])
def test_the_applications_own_cleanup_is_filed_nowhere_when_the_collector_runs_it(
    tmp_path: Path, drop: Callable[[Path], None]
) -> None:
    drop(tmp_path)
    b = _collect_inside_b(tmp_path)
    assert _tags(b.dir) == ["B-own"]
    assert _wire(b.dir) == "scoped-truncated"  # the record may have been its own
    assert _unattributed(b.dir) == 1


def test_it_is_not_given_to_a_recorder_set_for_the_whole_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hooks, "_ensure_recorder", lambda _writer: None)  # B has none
    b = _Running(tmp_path, "B")
    recorder = er.EventRecorder(tmp_path / "singleton", "r", "c")
    (tmp_path / "singleton").mkdir()

    class _Records:
        def __del__(self) -> None:
            er.get_current_recorder().record_network_event(  # type: ignore[union-attr]
                "GET", "https://example.invalid/", "example.invalid")

    previous = er.get_process_recorder()
    er.set_current_recorder(recorder)
    try:
        cycle: list[Any] = [_Records()]
        cycle.append(cycle)
        del cycle
        b.context.run(gc.collect)
    finally:
        er.set_current_recorder(previous)
        b.finish()
    assert _records(tmp_path / "singleton", "network_events.jsonl") == []


# --------------------------------------------------------------------------- #
# what must still be recorded
# --------------------------------------------------------------------------- #


def test_a_collection_during_a_call_takes_nothing_from_it(tmp_path: Path) -> None:
    run = _Running(tmp_path, "A")

    def handler(_request: Any) -> httpx.Response:
        gc.collect()
        return httpx.Response(200, json={"id": "x", "model": "m", "choices": []})

    def call() -> None:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            client.post(_URL, json={"model": "m", "messages": [
                {"role": "user", "content": "tag:A-own;"}]})
        _llm("A-later")

    run.context.run(call)
    run.finish()
    assert _tags(run.dir) == ["A-own", "A-later"]
    assert _wire(run.dir) == "installed"


@pytest.mark.parametrize("kind", ["stream", "async-stream", "body", "async-body", "urllib3"])
def test_a_collected_stream_is_still_recorded_in_its_own_run(tmp_path: Path, kind: str) -> None:
    """A stream carries its own scope, so the collector running it changes nothing."""
    a = _Running(tmp_path / "a", "A")
    box = a.context.run(_dying_stream, kind)
    cycle: list[Any] = [box.pop()]
    cycle.append(cycle)
    del cycle
    b = _collect_inside_b(tmp_path)
    a.finish()
    assert len(_records(a.dir, "model-calls.jsonl")) == 1
    assert _tags(b.dir) == ["B-own"]
    assert _wire(b.dir) == "scoped-concurrent"


def test_the_only_capture_of_a_whole_process_still_records_a_finaliser(tmp_path: Path) -> None:
    """``nova capture``: one workload per process, so there is nobody else to mistake it for."""
    writer = CapsuleWriter("a", tmp_path)
    writer.open()
    hooks.install_all_deferred(writer=writer, parent_span_id="a")

    class _Says:
        def __del__(self) -> None:
            _llm("process-cleanup")

    cycle: list[Any] = [_Says()]
    cycle.append(cycle)
    del cycle
    gc.collect()
    hooks.uninstall_all()
    assert _tags(writer.capsule_dir) == ["process-cleanup"]


@pytest.mark.parametrize("kind", ["stream", "async-stream", "body", "async-body", "urllib3"])
def test_a_stream_collected_in_its_own_context_is_still_recorded(
    tmp_path: Path, kind: str
) -> None:
    a = _Running(tmp_path, "A")
    box = a.context.run(_dying_stream, kind)
    cycle: list[Any] = [box.pop()]
    cycle.append(cycle)
    del cycle
    a.context.run(gc.collect)
    a.finish()
    assert len(_records(a.dir, "model-calls.jsonl")) == 1
    assert _wire(a.dir) == "installed"


@pytest.mark.parametrize("enter", ["entered_scope", "run_with_scope"])
def test_a_scope_entered_during_a_collection_is_honoured(tmp_path: Path, enter: str) -> None:
    """Even the one that was interrupted: it was brought along, not stumbled into."""
    run = _Running(tmp_path, "A")
    scope = run.context.run(er.current_scope_snapshot)

    class _Says:
        def __del__(self) -> None:
            if enter == "entered_scope":
                with er.entered_scope(scope):
                    _llm("A-own")
            else:
                er.run_with_scope(scope, _llm, "A-own")

    cycle: list[Any] = [_Says()]
    cycle.append(cycle)
    del cycle
    run.context.run(gc.collect)
    run.finish()
    assert _tags(run.dir) == ["A-own"]


def test_what_a_finaliser_puts_off_until_later_is_still_nobodys(tmp_path: Path) -> None:
    b = _Running(tmp_path, "B")
    later: list[CaptureBinding] = []

    class _Opens:
        def __del__(self) -> None:
            later.append(CaptureBinding.capture())  # a stream opened by a finaliser

    cycle: list[Any] = [_Opens()]
    cycle.append(cycle)
    del cycle
    b.context.run(gc.collect)
    b.context.run(later[0].run, _llm, "late")
    b.finish()
    assert _tags(b.dir) == []


def test_a_collection_inside_a_suppressed_block_records_and_marks_nothing(tmp_path: Path) -> None:
    run = _Running(tmp_path, "A")

    class _Says:
        def __del__(self) -> None:
            _llm("cleanup")

    def body() -> None:
        with er.suppressed_capture():
            cycle: list[Any] = [_Says()]
            cycle.append(cycle)
            del cycle
            gc.collect()

    run.context.run(body)
    run.finish()
    assert _tags(run.dir) == []
    assert _wire(run.dir) == "installed"


# --------------------------------------------------------------------------- #
# what a collection schedules for later runs after it, with the context it copied
# --------------------------------------------------------------------------- #


def _run_a_and_collect_inside_b(
    tmp_path: Path, make_garbage: Callable[[asyncio.AbstractEventLoop], None]
) -> tuple[_Running, _Running]:
    """Garbage made in run A; a collection starts in run B; both are then still running."""
    a, b = _Running(tmp_path / "a", "A"), _Running(tmp_path / "b", "B")

    async def main() -> None:
        loop = asyncio.get_running_loop()

        async def make() -> None:
            make_garbage(loop)

        await loop.create_task(make(), context=a.context)

        async def collect_then_work() -> None:
            gc.collect()
            await asyncio.sleep(0.05)  # what the collection scheduled runs here
            _llm("B-own")

        await loop.create_task(collect_then_work(), context=b.context)

    asyncio.run(main())
    a.finish()
    b.finish()
    return a, b


def _del_that_makes_a_task(loop: asyncio.AbstractEventLoop) -> None:
    async def late() -> None:
        _llm("A-cleanup")

    class _Schedules:
        def __init__(self) -> None:
            self.me = self  # a cycle: only a collection frees it

        def __del__(self) -> None:
            loop.create_task(late())

    _Schedules()


def _del_that_calls_soon(loop: asyncio.AbstractEventLoop) -> None:
    class _Schedules:
        def __init__(self) -> None:
            self.me = self

        def __del__(self) -> None:
            loop.call_soon_threadsafe(_llm, "A-cleanup")

    _Schedules()


def _del_that_starts_a_thread(_loop: asyncio.AbstractEventLoop) -> None:
    import threading

    class _Starts:
        def __init__(self) -> None:
            self.me = self

        def __del__(self) -> None:
            # Not joined: the thread runs after the collection, whenever it is scheduled.
            threading.Thread(target=lambda: (_wait(), _llm("A-cleanup"))).start()

    _Starts()


def _wait() -> None:
    import time

    time.sleep(0.2)


@pytest.mark.parametrize(
    "make_garbage",
    [_del_that_makes_a_task, _del_that_calls_soon, _del_that_starts_a_thread],
    ids=["task", "call-soon", "thread"],
)
def test_what_a_finaliser_schedules_for_later_is_nobodys_when_it_runs(
    tmp_path: Path, make_garbage: Callable[[asyncio.AbstractEventLoop], None]
) -> None:
    a, b = _run_a_and_collect_inside_b(tmp_path, make_garbage)
    import time

    time.sleep(0.4)  # the thread of the last variant may still be running
    assert _tags(b.dir) == ["B-own"]
    assert _tags(a.dir) == []


def test_an_async_generator_asyncio_finalises_is_nobodys_when_it_runs(tmp_path: Path) -> None:
    """The finaliser asyncio installs schedules ``aclose()`` as a task after the collection."""
    a, b = _Running(tmp_path / "a", "A"), _Running(tmp_path / "b", "B")

    async def agen() -> Any:
        try:
            yield 1
            yield 2
        finally:
            _llm("A-cleanup")

    async def main() -> None:
        loop = asyncio.get_running_loop()

        async def abandon() -> None:
            generator = agen()
            await generator.__anext__()
            cycle: list[Any] = [generator]
            cycle.append(cycle)

        await loop.create_task(abandon(), context=a.context)

        async def collect_then_work() -> None:
            gc.collect()
            await asyncio.sleep(0.05)
            _llm("B-own")

        await loop.create_task(collect_then_work(), context=b.context)

    asyncio.run(main())
    a.finish()
    b.finish()
    assert _tags(b.dir) == ["B-own"]
    assert _tags(a.dir) == []
    assert _wire(b.dir) == "scoped-truncated"


def test_the_scope_is_put_back_when_the_collection_ends(tmp_path: Path) -> None:
    b = _Running(tmp_path, "B")
    seen: list[Any] = []

    class _Looks:
        def __del__(self) -> None:
            seen.append(er.current_scope())

    def body() -> tuple[Any, Any]:
        before = er.current_scope_snapshot()
        cycle: list[Any] = [_Looks()]
        cycle.append(cycle)
        del cycle
        gc.collect()
        return before, er.current_scope_snapshot()

    before, after = b.context.run(body)
    b.finish()
    assert before is not None and after is before
    assert seen and seen[0] is not before and not seen[0].live


def test_a_capture_a_finaliser_releases_leaves_its_slot_as_a_release_does(tmp_path: Path) -> None:
    run = _Running(tmp_path, "A")
    scope = run.context.run(er.current_scope_snapshot)
    assert scope is not None

    class _Releases:
        def __del__(self) -> None:
            er.unbind_capture(scope.handle)

    def body() -> Any:
        cycle: list[Any] = [_Releases()]
        cycle.append(cycle)
        del cycle
        gc.collect()
        return er.current_scope_snapshot()

    assert run.context.run(body) is None
    run.finish()


@pytest.mark.xfail(
    strict=True,
    reason="Cleanup started by a reference count is not a collection: it runs in the "
    "context of whoever dropped the last reference and cannot be told from that code's "
    "own work (Amendment 6, limit 1).",
)
def test_limit_cleanup_a_reference_count_starts_is_filed_where_it_runs(tmp_path: Path) -> None:
    a, b = _Running(tmp_path / "a", "A"), _Running(tmp_path / "b", "B")

    def generator() -> Any:
        try:
            yield 1
        finally:
            _llm("A-cleanup")

    held = [a.context.run(generator)]
    a.context.run(next, held[0])
    b.context.run(held.clear)  # B's code drops the last reference
    b.call("B-own")
    a.finish()
    b.finish()
    assert _tags(b.dir) == ["B-own"]


def test_a_context_whose_capture_had_already_ended_stays_so_after_a_collection(
    tmp_path: Path,
) -> None:
    """Only a scope released *during* the collection is tidied; an older ended one is left."""
    a, b = _Running(tmp_path / "a", "A"), _Running(tmp_path / "b", "B")
    scope = a.context.run(er.current_scope_snapshot)
    assert scope is not None
    contextvars.Context().run(a.cap.finish)  # released from elsewhere: a.context keeps the ended scope
    assert not scope.live
    after = a.context.run(lambda: (gc.collect(), er.current_scope_snapshot())[1])
    b.finish()
    assert after is scope
