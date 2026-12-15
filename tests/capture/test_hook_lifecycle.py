"""The shared capture hooks live while any capture lives (ADR-0224).

One section per guarantee. Every test drives the real wire hooks, the real capsule writer
and the real adapter core; the model is an in-memory HTTP transport and every value is made
up. The assertions are on capsule contents.
"""
from __future__ import annotations

import _thread
import asyncio
import contextvars
import gc
import json
import os
import queue
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
import yaml

from novafabric.adapters._capsule import AdapterCapture, begin_capture
from novafabric.adapters._streaming import (
    Closer,
    close_when_collected,
    guard_async_iterator,
    guard_iterator,
)
from novafabric.capture import _locks, hooks
from novafabric.capture import event_recorder as er
from novafabric.capture.capsule import CapsuleWriter

_flag: contextvars.ContextVar[bool] = contextvars.ContextVar("test_lifecycle", default=False)
_URL = "https://api.openai.com/v1/chat/completions"
_TIMEOUT = 10.0
_REAL_SEND = httpx.Client.send


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")  # keep bodies: they say who called
    monkeypatch.delenv(hooks.STRICT_ENV_VAR, raising=False)
    hooks.uninstall_all()
    yield
    cleaner = threading.Thread(target=hooks.uninstall_all, daemon=True)
    cleaner.start()
    cleaner.join(_TIMEOUT)
    if cleaner.is_alive():
        # A test left a thread stuck holding a capture lock. New locks let the session
        # go on, so that a deadlock is reported as a failure and not as a hang.
        hooks._after_fork_in_child()
        monkeypatch.setattr(hooks, "_fork_interrupted", False)
        pytest.fail("a capture lock was still held after the test")


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _response() -> httpx.Response:
    return httpx.Response(200, json={"id": "x", "model": "m", "choices": [
        {"message": {"role": "assistant", "content": "ok"}}]})


def _llm(tag: str, handler: Callable[[httpx.Request], httpx.Response] | None = None) -> None:
    transport = httpx.MockTransport(handler or (lambda _request: _response()))
    with httpx.Client(transport=transport) as client:
        client.post(_URL, json={"model": "m", "messages": [
            {"role": "user", "content": f"tag:{tag};"}]})


def _records(cap_dir: Path, name: str = "model-calls.jsonl") -> list[dict[str, Any]]:
    path = cap_dir / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _tags(cap_dir: Path) -> list[str]:
    found = []
    for record in _records(cap_dir):
        text = json.dumps(record)
        if "tag:" in text:
            found.append(text.split("tag:", 1)[1].split(";", 1)[0])
    return found


def _health(cap_dir: Path) -> dict[str, Any]:
    path = cap_dir / "capture-health.json"
    return json.loads(path.read_text()) if path.exists() else {}


def _unattributed(cap_dir: Path, stream: str = "model-calls.jsonl") -> int:
    return int(_health(cap_dir).get("unattributed_events", {}).get(stream, 0))


def _wire(cap_dir: Path) -> str:
    return str(yaml.safe_load((cap_dir / "capsule.yaml").read_text())["metadata"]["wire_capture"])


def _layers() -> int:
    """How many NovaFabric wrappers sit on ``httpx.Client.send``."""
    depth, function = 0, httpx.Client.send
    while function is not _REAL_SEND and hasattr(function, "__wrapped__"):
        depth, function = depth + 1, function.__wrapped__
    return depth


def _capture(root: Path, name: str) -> AdapterCapture:
    cap = begin_capture(framework="smolagents", run_name=name, data_dir=root)
    assert isinstance(cap, AdapterCapture)
    return cap


def _elsewhere(fn: Callable[[], Any]) -> Any:
    """Run *fn* in a new, empty context: a sibling capture, not a nested one."""
    return contextvars.Context().run(fn)


class _Running:
    """A capture live in its own context until :meth:`finish`, like a concurrent run."""

    def __init__(self, root: Path, name: str) -> None:
        self.context = contextvars.Context()
        self.cap = self.context.run(_capture, root, name)
        self.dir = self.cap.cap_dir

    def call(self, tag: str) -> None:
        self.context.run(_llm, tag)

    def finish(self) -> None:
        self.context.run(self.cap.finish)


def _capsules(root: Path) -> list[Path]:
    return sorted(p.parent for p in root.glob("*/capsule.yaml"))


def _stream(root: Path, name: str, steps: int = 2) -> tuple[Iterator[str], Path]:
    cap = _capture(root, name)

    def run() -> Iterator[str]:
        for i in range(1, steps + 1):
            _llm(f"{name}{i}")
            yield f"{name}{i}"

    closer = Closer(cap)
    guarded = guard_iterator(run(), closer, _flag)
    close_when_collected(guarded, closer)
    return guarded, cap.cap_dir


def _native_thread(fn: Callable[[], Any]) -> None:
    """A thread no hook sees, as one started by native code: it carries no scope."""
    done, errors = threading.Event(), []

    def body() -> None:
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised in the test thread
            errors.append(exc)
        finally:
            done.set()

    _thread.start_new_thread(body, ())
    assert done.wait(_TIMEOUT)
    if errors:
        raise errors[0]


class _Worker:
    """A queue consumer thread. It keeps the scope, if any, it was started under."""

    def __init__(self) -> None:
        self._jobs: queue.Queue[tuple[Callable[[], Any], threading.Event] | None] = queue.Queue()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while (job := self._jobs.get()) is not None:
            function, done = job
            try:
                function()
            finally:
                done.set()

    def submit(self, function: Callable[[], Any]) -> threading.Event:
        done = threading.Event()
        self._jobs.put((function, done))
        return done

    def run(self, function: Callable[[], Any]) -> None:
        assert self.submit(function).wait(_TIMEOUT)

    def stop(self) -> None:
        self._jobs.put(None)
        self._thread.join(_TIMEOUT)


# --------------------------------------------------------------------------- #
# G1 - exactly one installed hook layer
# --------------------------------------------------------------------------- #


class TestExactlyOneLayer:
    def test_overlapping_captures_share_one_layer(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        assert _layers() == 1
        a.finish()
        c = _Running(tmp_path, "C")  # claims while B still holds the layer
        assert _layers() == 1
        c.finish()
        b.finish()
        assert _layers() == 0

    def test_an_import_deferred_install_does_not_get_a_second_layer(
        self, tmp_path: Path
    ) -> None:
        outer = CapsuleWriter("outer", tmp_path)
        outer.open()
        hooks.install_all_deferred(outer, "o" * 16)
        assert _layers() == 1
        a = _Running(tmp_path, "A")
        assert _layers() == 1, "an adapter stacked a second layer on --fast-emit"
        a.call("A1")
        a.finish()
        assert _layers() == 1, "the adapter removed the whole-process capture's hooks"
        _llm("outer1")
        assert _tags(outer.capsule_dir) == ["outer1"]
        assert _tags(a.dir) == ["A1"]


# --------------------------------------------------------------------------- #
# G2 - task-scoped recorder and writer attribution
# --------------------------------------------------------------------------- #


class TestAttribution:
    def test_a_capture_joining_a_deferred_layer_keeps_its_threads(
        self, tmp_path: Path
    ) -> None:
        """A deferred install brings no thread propagation; the next capture adds it."""
        whole = CapsuleWriter("p", tmp_path)
        whole.open()
        token = hooks.install_all_deferred(writer=whole, parent_span_id="p")
        run = _Running(tmp_path, "B")

        def call_on_a_thread() -> None:
            held = contextvars.copy_context()  # the scope, handed over explicitly
            thread = threading.Thread(target=held.run, args=(_llm, "B-thread"))
            thread.start()
            thread.join(_TIMEOUT)

        run.context.run(call_on_a_thread)
        run.finish()
        hooks.uninstall_all(token)
        assert _tags(run.dir) == ["B-thread"]
        assert _tags(whole.capsule_dir) == []

    def test_a_participants_records_carry_its_own_span(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        b.call("B1")
        b.finish()
        a.finish()
        (record,) = _records(b.dir)
        assert record["parent_span_id"] == b.cap.root_span_id

    def test_network_events_name_their_own_capsule(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        b.call("B1")
        a.call("A1")
        a.finish()
        b.finish()
        for cap_dir in (a.dir, b.dir):
            events = _records(cap_dir, "network_events.jsonl")
            assert [e["run_id"] for e in events] == [cap_dir.name]

    def test_a_hook_that_writes_its_constructor_writer_is_scoped_too(
        self, tmp_path: Path
    ) -> None:
        """Third-party plugin hooks write ``self._writer`` directly."""
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        layer_writer = next(h._writer for h in hooks._installed if hasattr(h, "_writer"))
        record = {"parent_span_id": "0" * 16, "started_at": "2000-01-01T00:00:00.000000Z",
                  "request": "tag:plugin;"}
        b.context.run(layer_writer.append_model_call, dict(record))
        a.finish()
        b.finish()
        assert _tags(b.dir) == ["plugin"]
        assert _tags(a.dir) == []

    @pytest.mark.parametrize("kind", ["sync", "async"])
    def test_interleaved_decorated_generators_keep_their_own_calls(
        self, tmp_path: Path, kind: str
    ) -> None:
        from novafabric.sdk.agent import agent

        def make(name: str) -> Any:
            if kind == "sync":
                @agent(name=name, version="1", capsule_dir=tmp_path / name)
                def run() -> Iterator[int]:
                    _llm(f"{name}1")
                    yield 1
                    _llm(f"{name}2")
                    yield 2
            else:
                @agent(name=name, version="1", capsule_dir=tmp_path / name)
                async def run() -> AsyncIterator[int]:
                    _llm(f"{name}1")
                    yield 1
                    _llm(f"{name}2")
                    yield 2
            return run()

        if kind == "sync":
            a, b = make("A"), make("B")
            next(a)
            next(b)
            _llm("caller")
            list(a)
            list(b)
        else:
            async def drive() -> None:
                a, b = make("A"), make("B")
                await anext(a)
                await anext(b)
                _llm("caller")
                async for _ in a:
                    pass
                async for _ in b:
                    pass

            asyncio.run(drive())

        a_dir, = (tmp_path / "A").iterdir()
        b_dir, = (tmp_path / "B").iterdir()
        assert _tags(a_dir) == ["A1", "A2"]
        assert _tags(b_dir) == ["B1", "B2"]

    def test_a_decorated_generator_keeps_send_throw_close_and_return(
        self, tmp_path: Path
    ) -> None:
        from novafabric.sdk.agent import agent

        closed: list[bool] = []

        @agent(name="echo", version="1", capsule_dir=tmp_path)
        def echo() -> Any:
            try:
                got = yield "ready"
                try:
                    yield f"sent {got}"
                except KeyError:
                    yield "thrown"
                return "done"
            finally:
                closed.append(True)

        gen = echo()
        assert next(gen) == "ready"
        assert gen.send("x") == "sent x"
        assert gen.throw(KeyError("k")) == "thrown"
        with pytest.raises(StopIteration) as stop:
            next(gen)
        assert stop.value.value == "done"
        second = echo()
        next(second)
        second.close()
        assert closed == [True, True]
        assert hooks.current_hook_owner() is None

    def test_interleaved_adk_invocations_keep_their_model_calls(self, tmp_path: Path) -> None:
        from novafabric.adapters.google_adk import NovaAdkPlugin

        plugin = NovaAdkPlugin(tmp_path)

        async def run(name: str) -> AsyncIterator[int]:
            ctx = SimpleNamespace(invocation_id=name)
            await plugin.before_run_callback(invocation_context=ctx)
            for i in (1, 2):
                await plugin.before_model_callback(callback_context=ctx, llm_request=None)
                _llm(f"{name}{i}")
                yield i
            await plugin.after_run_callback(invocation_context=ctx)

        async def drive() -> None:
            a, b = run("A"), run("B")
            await anext(a)
            await anext(b)
            async for _ in a:
                pass
            async for _ in b:
                pass

        with patch("novafabric.adapters.google_adk.capture_environment", return_value={}):
            asyncio.run(drive())

        by_inv = {
            yaml.safe_load((d / "capsule.yaml").read_text())["metadata"]["adk_invocation_id"]: d
            for d in _capsules(tmp_path)
        }
        assert _tags(by_inv["A"]) == ["A1", "A2"]
        assert _tags(by_inv["B"]) == ["B1", "B2"]

    def test_a_deferred_engine_run_does_not_stay_bound_in_its_caller(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """LlamaIndex returns a future before the run ends."""
        from novafabric.adapters.llamaindex import wrap_engine

        for module in ("llama_index", "llama_index.core"):
            monkeypatch.setitem(sys.modules, module, sys.modules.get(module) or MagicMock())

        async def drive() -> None:
            loop = asyncio.get_running_loop()
            release = asyncio.Event()

            class Engine:
                def __init__(self, name: str) -> None:
                    self.name = name

                def query(self) -> asyncio.Future[None]:
                    async def work() -> None:
                        _llm(f"{self.name}1")
                        await release.wait()
                        _llm(f"{self.name}2")

                    return loop.create_task(work())

            a = wrap_engine(Engine("A"), method="query", run_name="A", data_dir=tmp_path)
            b = wrap_engine(Engine("B"), method="query", run_name="B", data_dir=tmp_path)
            first, second = a.query(), b.query()
            await asyncio.sleep(0)
            _llm("caller")
            release.set()
            await asyncio.gather(first, second)
            await asyncio.sleep(0)

        asyncio.run(drive())

        by_name = {
            yaml.safe_load((d / "capsule.yaml").read_text())["command"][0]: d
            for d in _capsules(tmp_path)
        }
        assert _tags(by_name["@llamaindex:A"]) == ["A1", "A2"]
        assert _tags(by_name["@llamaindex:B"]) == ["B1", "B2"]


    def test_interleaved_a2a_streams_keep_the_callers_calls_out(self, tmp_path: Path) -> None:
        pytest.importorskip("a2a.client.base_client")
        from novafabric.adapters.a2a import NovaA2AInterceptor

        interceptor = NovaA2AInterceptor(tmp_path)
        card = SimpleNamespace(name="remote")

        def args(result: Any = None) -> SimpleNamespace:
            return SimpleNamespace(
                method="send_message_streaming", agent_card=card, input=None, result=result
            )

        async def drive() -> None:
            # A protobuf-like event carrying neither a message nor a final state.
            working = SimpleNamespace(HasField=lambda _field: False)
            a = args()
            await interceptor.before(a)
            _llm("A1")
            await interceptor.after(args(working))
            assert not _capsules(tmp_path), "the event must not have ended the call"
            _llm("caller")
            await interceptor.after(args(SimpleNamespace()))

        asyncio.run(drive())
        (cap_dir,) = _capsules(tmp_path)
        assert _tags(cap_dir) == ["A1"]

    def test_a_coroutine_from_a_sync_engine_entry_point_keeps_its_own_calls(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.adapters.llamaindex import wrap_engine

        for module in ("llama_index", "llama_index.core"):
            monkeypatch.setitem(sys.modules, module, sys.modules.get(module) or MagicMock())

        class Engine:
            def __init__(self, name: str) -> None:
                self.name = name

            def query(self) -> Any:
                async def work() -> str:
                    _llm(f"{self.name}1")
                    return "done"

                return work()

        async def drive() -> None:
            a = wrap_engine(Engine("A"), method="query", run_name="A", data_dir=tmp_path)
            b = wrap_engine(Engine("B"), method="query", run_name="B", data_dir=tmp_path)
            first, second = a.query(), b.query()
            _llm("caller")
            await asyncio.gather(first, second)

        asyncio.run(drive())

        by_name = {
            yaml.safe_load((d / "capsule.yaml").read_text())["command"][0]: d
            for d in _capsules(tmp_path)
        }
        assert _tags(by_name["@llamaindex:A"]) == ["A1"]
        assert _tags(by_name["@llamaindex:B"]) == ["B1"]


# --------------------------------------------------------------------------- #
# G3 - no premature hook removal
# --------------------------------------------------------------------------- #


class TestNoPrematureRemoval:
    def test_a_later_run_keeps_every_call_when_the_first_one_finishes(
        self, tmp_path: Path
    ) -> None:
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        b.call("B1")
        a.finish()
        assert _layers() == 1, "the first release removed the hooks of a running capture"
        b.call("B2")
        b.finish()
        assert _tags(b.dir) == ["B1", "B2"]
        assert _wire(b.dir) == "scoped-concurrent"
        assert _layers() == 0
        assert er.get_current_recorder() is None

    def test_the_owners_release_keeps_thread_propagation(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        a.finish()

        def in_a_thread() -> None:
            thread = threading.Thread(target=_llm, args=("B-thread",))
            thread.start()
            thread.join(_TIMEOUT)

        b.context.run(in_a_thread)
        b.finish()
        assert _tags(b.dir) == ["B-thread"]

    def test_concurrent_claims_and_releases_lose_nothing(self, tmp_path: Path) -> None:
        errors: list[BaseException] = []
        done: list[tuple[Path, str]] = []

        def worker(index: int) -> None:
            try:
                for turn in range(5):
                    name = f"w{index}t{turn}"
                    cap = _capture(tmp_path, name)
                    _llm(name)
                    cap.finish()
                    done.append((cap.cap_dir, name))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with patch("novafabric.adapters._capsule.capture_environment", return_value={}):
            threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(60)

        assert not errors and not any(t.is_alive() for t in threads)
        assert len(done) == 30
        for cap_dir, name in done:
            assert _tags(cap_dir) == [name]
        assert _layers() == 0


# --------------------------------------------------------------------------- #
# G4 - no writes to finalized capsules
# --------------------------------------------------------------------------- #


def _snapshot(cap_dir: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(cap_dir)): p.read_bytes()
        for p in sorted(cap_dir.rglob("*")) if p.is_file()
    }


class TestNoWritesAfterFinalisation:
    def test_release_alone_stops_the_recorder(self, tmp_path: Path) -> None:
        """A release with no marker read first, as a whole-program capture makes."""
        writer = CapsuleWriter("a", tmp_path)
        writer.open()
        token = hooks.install_all(writer=writer, parent_span_id="a")
        recorder = er.get_current_recorder()
        assert recorder is not None
        hooks.uninstall_all(token)
        recorder.record_network_event("GET", "https://example.invalid/", "example.invalid")
        assert _records(writer.capsule_dir, "network_events.jsonl") == []

    @pytest.mark.parametrize("another_run_live", [False, True])
    def test_a_call_that_returns_after_its_capture_closed_is_not_written(
        self, tmp_path: Path, another_run_live: bool
    ) -> None:
        entered, gate = threading.Event(), threading.Event()

        def slow(_request: httpx.Request) -> httpx.Response:
            entered.set()
            assert gate.wait(_TIMEOUT)
            return _response()

        a = _Running(tmp_path, "A")
        other = _Running(tmp_path, "B") if another_run_live else None
        # A copy: it holds the same scope, and finish() enters the original meanwhile.
        worker = threading.Thread(target=a.context.copy().run, args=(_llm, "A-slow", slow))
        worker.start()
        assert entered.wait(_TIMEOUT)
        a.finish()
        before = _snapshot(a.dir)
        gate.set()
        worker.join(_TIMEOUT)

        assert _snapshot(a.dir) == before
        if other is not None:
            other.finish()
            assert _tags(other.dir) == []

    def test_a_recorder_kept_past_its_capture_writes_nothing(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        kept_recorder = a.context.run(er.get_current_recorder)
        kept_writer = a.context.run(er.get_current_writer)
        a.finish()
        before = _snapshot(a.dir)
        kept_recorder.record_network_event(method="GET", url="https://x.invalid/", host="x.invalid")
        kept_writer.append_model_call({"request": "tag:late;"})
        assert _snapshot(a.dir) == before
        b.finish()


# --------------------------------------------------------------------------- #
# G5 - each capsule holds only the records of its own run
# --------------------------------------------------------------------------- #


class TestCapsulesHoldOnlyTheirOwnRecords:
    def test_the_callers_call_between_two_steps_is_in_no_capsule(self, tmp_path: Path) -> None:
        a, a_dir = _stream(tmp_path, "A")
        next(a)
        _llm("caller")
        list(a)
        assert _tags(a_dir) == ["A1", "A2"]
        assert _unattributed(a_dir) == 1

    def test_with_two_streams_the_callers_call_marks_both(self, tmp_path: Path) -> None:
        a, a_dir = _stream(tmp_path, "A")
        b, b_dir = _stream(tmp_path, "B")
        next(a)
        next(b)
        _llm("caller")
        list(a)
        list(b)
        assert _tags(a_dir) == ["A1", "A2"]
        assert _tags(b_dir) == ["B1", "B2"]
        assert _unattributed(a_dir) == 1
        assert _unattributed(b_dir) == 1
        assert _unattributed(a_dir, "network_events.jsonl") == 1

    def test_a_thread_that_outlives_its_capture_files_nothing_anywhere(
        self, tmp_path: Path
    ) -> None:
        go = threading.Event()
        a = _Running(tmp_path, "A")
        thread = a.context.run(
            lambda: threading.Thread(target=lambda: (go.wait(_TIMEOUT), _llm("A-stray")))
        )
        a.context.run(thread.start)
        a.finish()
        b = _Running(tmp_path, "B")
        go.set()
        thread.join(_TIMEOUT)
        b.finish()
        assert _tags(a.dir) == []
        assert _tags(b.dir) == []
        assert _unattributed(b.dir) == 1

    def test_a_long_unscoped_call_is_not_given_to_the_capture_that_came_after(
        self, tmp_path: Path
    ) -> None:
        """A call with no scope is no capture's, however the captures come and go."""
        entered, gate = threading.Event(), threading.Event()

        def slow(_request: httpx.Request) -> httpx.Response:
            entered.set()
            assert gate.wait(_TIMEOUT)
            return _response()

        a = _Running(tmp_path, "A")
        worker = threading.Thread(target=_native_thread, args=(lambda: _llm("stray", slow),))
        worker.start()
        assert entered.wait(_TIMEOUT)
        b = _Running(tmp_path, "B")
        a.finish()
        gate.set()
        worker.join(_TIMEOUT)
        b.finish()
        assert _tags(b.dir) == []
        assert _unattributed(b.dir) == 1

    def test_finalisation_traffic_of_one_capture_is_not_recorded_in_another(
        self, tmp_path: Path
    ) -> None:
        from novafabric.capture import finalize

        b = _Running(tmp_path, "B")
        a = _capture(tmp_path, "A")
        with patch.object(finalize, "seal_capsule", lambda *_a: _llm("A-finalising")):
            a.finish()
        b.finish()
        assert _tags(b.dir) == []
        assert _unattributed(b.dir) == 0  # it is not B's loss either


# --------------------------------------------------------------------------- #
# G6 - abandoned generators, cancellation, exceptions, repeated cleanup
# --------------------------------------------------------------------------- #


class TestCleanup:
    def test_an_abandoned_stream_releases_its_capture(self, tmp_path: Path) -> None:
        a, a_dir = _stream(tmp_path, "A")
        next(a)
        del a
        gc.collect()
        assert yaml.safe_load((a_dir / "capsule.yaml").read_text())["status"] == "partial"
        assert _layers() == 0

    def test_a_stream_never_started_releases_its_capture(self, tmp_path: Path) -> None:
        a, _ = _stream(tmp_path, "A")
        del a
        gc.collect()
        assert _layers() == 0
        assert hooks.current_hook_owner() is None

    def test_a_cancelled_async_stream_releases_only_itself(self, tmp_path: Path) -> None:
        b = _Running(tmp_path, "B")

        async def drive() -> Path:
            cap = _capture(tmp_path, "A")

            async def steps() -> AsyncIterator[int]:
                _llm("A1")
                yield 1
                await asyncio.sleep(_TIMEOUT)
                yield 2

            stream = guard_async_iterator(steps(), Closer(cap), _flag)

            async def consume() -> None:
                async for _ in stream:
                    pass

            task = asyncio.create_task(consume())
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return cap.cap_dir

        a_dir = asyncio.run(drive())
        assert yaml.safe_load((a_dir / "capsule.yaml").read_text())["status"] == "partial"
        assert _layers() == 1
        b.call("B1")
        b.finish()
        assert _tags(b.dir) == ["B1"]
        assert _layers() == 0

    def test_releasing_twice_releases_one_capture(self, tmp_path: Path) -> None:
        wa, wb = CapsuleWriter("a", tmp_path), CapsuleWriter("b", tmp_path)
        wa.open()
        wb.open()
        ta = hooks.install_all(writer=wa, parent_span_id="a")
        tb = _elsewhere(lambda: hooks.install_all(writer=wb, parent_span_id="b"))
        assert hooks.uninstall_all(ta) is False  # B still holds the layer
        assert hooks.uninstall_all(ta) is False
        assert hooks.uninstall_all("own:unknown") is False
        assert hooks.uninstall_all("") is False
        assert _layers() == 1
        assert hooks.uninstall_all(tb) is True
        assert hooks.uninstall_all(tb) is False
        assert _layers() == 0

    def test_a_release_run_by_the_collector_inside_the_lock_does_not_deadlock(
        self, tmp_path: Path
    ) -> None:
        writer = CapsuleWriter("a", tmp_path)
        writer.open()
        token = hooks.install_all(writer=writer, parent_span_id="a")
        done = threading.Event()

        def reenter() -> None:
            with hooks._LAYER_LOCK, hooks._lifecycle.LOCK, hooks._HOOK_OWNER_LOCK:
                with er._binding_lock:
                    hooks.uninstall_all(token)
            done.set()

        threading.Thread(target=reenter, daemon=True).start()
        assert done.wait(_TIMEOUT), "a finalizer that runs inside the lock would hang"

    @pytest.mark.parametrize(
        "inside_write",
        ["novafabric.capture.capsule.append_line", "novafabric.capture.event_recorder.append_line"],
        ids=["capsule-writer", "recorder"],
    )
    def test_a_collector_release_during_a_write_cannot_deadlock_another_release(
        self, tmp_path: Path, inside_write: str
    ) -> None:
        """A writes, the collector releases C on that thread, another thread releases A."""
        writers = [CapsuleWriter(n, tmp_path) for n in ("a", "c")]
        for writer in writers:
            writer.open()
        ta = hooks.install_all(writer=writers[0], parent_span_id="a")
        tc = _elsewhere(lambda: hooks.install_all(writer=writers[1], parent_span_id="c"))
        a_context = contextvars.copy_context()
        writing, releasing, done = threading.Event(), threading.Event(), threading.Event()

        def finalizer_on_the_writing_thread(*_args: Any, **_kwargs: Any) -> None:
            if writing.is_set():
                return
            writing.set()
            releasing.wait(_TIMEOUT)
            hooks.uninstall_all(tc)
            done.set()

        def write() -> None:
            if "event_recorder" in inside_write:
                er.get_current_recorder().record_network_event(
                    "GET", "https://example.invalid/", "example.invalid"
                )
            else:
                _llm("A1")

        def release_a() -> None:
            writing.wait(_TIMEOUT)
            releasing.set()
            hooks.uninstall_all(ta)

        with patch(inside_write, finalizer_on_the_writing_thread):
            threads = [
                threading.Thread(target=a_context.run, args=(write,), daemon=True),
                threading.Thread(target=release_a, daemon=True),
            ]
            for thread in threads:
                thread.start()
            assert done.wait(_TIMEOUT), "the two releases are waiting for each other"
            for thread in threads:
                thread.join(_TIMEOUT)
        assert not any(thread.is_alive() for thread in threads)
        _join_deferred()  # the collector's release was handed on
        assert _layers() == 0

    def test_the_collector_can_release_the_capture_being_appended_to(
        self, tmp_path: Path
    ) -> None:
        writer = CapsuleWriter("a", tmp_path)
        writer.open()
        token = hooks.install_all(writer=writer, parent_span_id="a")
        context = contextvars.copy_context()
        entered, done = threading.Event(), threading.Event()

        def release_on_this_thread(*_args: Any, **_kwargs: Any) -> None:
            if entered.is_set():
                return
            entered.set()
            hooks.uninstall_all(token)
            done.set()

        def write() -> None:
            er.get_current_recorder().record_network_event(
                "GET", "https://example.invalid/", "example.invalid")

        with patch("novafabric.capture.event_recorder.append_line", release_on_this_thread):
            thread = threading.Thread(target=context.run, args=(write,), daemon=True)
            thread.start()
            assert done.wait(_TIMEOUT), "the release is waiting for its own thread's append"
            thread.join(_TIMEOUT)
        _join_deferred()  # made inside a capture lock, so handed on
        assert _layers() == 0

    def test_a_release_between_a_claim_and_its_registration_keeps_the_layer(
        self, tmp_path: Path
    ) -> None:
        """The collector can release the last capture while the next one is starting."""
        writers = [CapsuleWriter(n, tmp_path) for n in ("c", "n")]
        for writer in writers:
            writer.open()
        tc = hooks.install_all(writer=writers[0], parent_span_id="c")
        claim = hooks._claim_hook_ownership

        def claim_then_collect(*args: Any, **kwargs: Any) -> str:
            token = claim(*args, **kwargs)
            hooks.uninstall_all(tc)
            return token

        with patch.object(hooks, "_claim_hook_ownership", claim_then_collect):
            tn = hooks.install_all(writer=writers[1], parent_span_id="n")
        assert _layers() == 1
        _llm("new")
        hooks.uninstall_all(tn)
        assert _tags(writers[1].capsule_dir) == ["new"]

    def test_a_write_that_never_returns_does_not_hold_up_release(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(hooks._lifecycle, "CLOSE_WAIT_S", 0.2)
        run = _Running(tmp_path, "A")
        capture = hooks._lifecycle.get(run.cap.hook_token)
        assert capture is not None
        held, let_go = threading.Event(), threading.Event()

        def stuck_write() -> None:
            with capture.lock:
                held.set()
                let_go.wait(_TIMEOUT * 3)

        writer = threading.Thread(target=stuck_write, daemon=True)
        writer.start()
        assert held.wait(_TIMEOUT)
        release = threading.Thread(target=run.finish, daemon=True)
        release.start()
        release.join(_TIMEOUT / 2)
        hung = release.is_alive()
        let_go.set()
        release.join(_TIMEOUT)
        writer.join(_TIMEOUT)
        assert not hung, "release waited for a write with no bound"

    def test_an_exception_inside_a_capture_releases_it(self, tmp_path: Path) -> None:
        cap = _capture(tmp_path, "A")

        def steps() -> Iterator[int]:
            yield 1
            raise RuntimeError("model went away")

        stream = guard_iterator(steps(), Closer(cap), _flag)
        with pytest.raises(RuntimeError, match="model went away"):
            list(stream)
        assert _layers() == 0


# --------------------------------------------------------------------------- #
# G7 - unbound threads and ambiguous contexts
# --------------------------------------------------------------------------- #


class TestUnboundAndAmbiguous:
    def test_being_the_only_capture_does_not_make_a_record_its_own(
        self, tmp_path: Path
    ) -> None:
        a = _Running(tmp_path, "A")
        _native_thread(lambda: _llm("native"))
        a.finish()
        assert _tags(a.dir) == []
        assert _records(a.dir, "network_events.jsonl") == []
        assert _health(a.dir)["dropped_events"]["model-calls.jsonl"] == 1

    def test_an_unbound_write_to_the_layer_is_nobodys(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        b.finish()
        _native_thread(
            lambda: hooks._lifecycle.LayerWriter().append_model_call({"note": "tag:late;"}))
        a.finish()
        assert _tags(a.dir) == []
        assert _unattributed(a.dir) == 1
        assert _wire(a.dir) == "scoped-truncated"

    def test_with_two_captures_it_records_nothing_and_marks_both(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        _native_thread(lambda: _llm("native"))
        a.finish()
        b.finish()
        for cap_dir in (a.dir, b.dir):
            assert _tags(cap_dir) == []
            assert _records(cap_dir, "network_events.jsonl") == []
            assert _unattributed(cap_dir) == 1
            assert _health(cap_dir)["dropped_events"]["model-calls.jsonl"] == 1

    def test_the_mark_reaches_the_replayability_summary(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        _native_thread(lambda: _llm("native"))
        a.finish()
        b.finish()
        summary = json.loads((a.dir / "replayability.json").read_text())
        assert "model_call_not_recorded" in json.dumps(summary)

    def test_a_whole_process_capture_takes_what_no_scope_claims(self, tmp_path: Path) -> None:
        outer = CapsuleWriter("outer", tmp_path)
        outer.open()
        hooks.install_all(writer=outer, parent_span_id="o" * 16, process_wide=True)
        a = _Running(tmp_path, "A")
        _native_thread(lambda: _llm("native"))
        a.finish()
        assert _tags(outer.capsule_dir) == ["native"]
        assert _tags(a.dir) == []
        assert _unattributed(a.dir) == 1

    def test_the_subprocess_loader_declares_a_whole_process_capture(self) -> None:
        from novafabric.runners._sitecustomize import HOOK_LOADER

        assert "process_wide=True" in HOOK_LOADER


# --------------------------------------------------------------------------- #
# G8 - bounded scope and resource management
# --------------------------------------------------------------------------- #


class TestBounded:
    def test_past_the_cap_nothing_grows_and_nothing_is_guessed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(hooks, "_MAX_LIVE_SCOPES", 1)
        a = _Running(tmp_path, "A")
        over = _Running(tmp_path, "B")
        assert len(hooks._scope_bindings) == 1
        assert len(hooks._lifecycle.live_captures()) == 1
        over.call("B-over")
        over.finish()
        a.finish()
        assert _tags(a.dir) == []
        assert _tags(over.dir) == []
        assert _wire(over.dir) == "skipped-concurrent"
        assert _layers() == 0
        fresh = _Running(tmp_path, "C")  # the cap is free again once all are gone
        fresh.call("C1")
        fresh.finish()
        assert _tags(fresh.dir) == ["C1"]
        assert _wire(fresh.dir) == "installed"

    def test_nothing_is_retained_after_the_last_release(self, tmp_path: Path) -> None:
        for name in ("A", "B", "C"):
            run = _Running(tmp_path, name)
            run.call(name)
            run.finish()
        assert hooks._scope_bindings == {}
        assert hooks._lifecycle.live_captures() == []
        assert er._bindings == {}
        assert hooks._installed == []


# --------------------------------------------------------------------------- #
# G9 - fail-open capture, and opt-in strict mode
# --------------------------------------------------------------------------- #


class TestFailOpenAndStrict:
    def test_a_failing_health_report_does_not_reach_the_workload(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        _native_thread(lambda: _llm("native"))
        with patch.object(er.EventRecorder, "finalize_health", side_effect=OSError("disk")):
            a.finish()
        b.finish()
        assert _layers() == 0

    def test_a_failing_write_does_not_reach_the_workload(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        with patch.object(CapsuleWriter, "append_model_call", side_effect=OSError("disk")):
            a.call("A1")  # returns normally
        a.finish()
        assert _health(a.dir)["dropped_events"]["model-calls.jsonl"] == 1

    def test_strict_mode_counts_a_capture_that_could_not_bind(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        with patch.object(er, "bind_capture", side_effect=RuntimeError("no scope")):
            b = _Running(tmp_path, "B")
        a.finish()
        writer = CapsuleWriter("c", tmp_path)
        writer.open()
        with pytest.raises(hooks.ConcurrentCaptureRefused):
            hooks.install_all(writer=writer, parent_span_id="c", strict=True)
        b.finish()

    def test_strict_mode_refuses_while_any_capture_lives(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        a.finish()
        writer = CapsuleWriter("c", tmp_path)
        writer.open()
        with pytest.raises(hooks.ConcurrentCaptureRefused):
            hooks.install_all(writer=writer, parent_span_id="c", strict=True)
        assert len(hooks._lifecycle.live_captures()) == 1
        assert len(hooks._scope_bindings) == 1
        b.finish()
        hooks.uninstall_all(hooks.install_all(writer=writer, parent_span_id="c", strict=True))
        assert _layers() == 0


# --------------------------------------------------------------------------- #
# A capsule never claims more than it recorded
# --------------------------------------------------------------------------- #


class TestTheMarkerNeverOverclaims:
    """``installed`` means: every record is in this capsule, and each is this run's."""

    def test_a_worker_thread_from_an_earlier_run(self, tmp_path: Path) -> None:
        first = _Running(tmp_path, "R1")
        worker = first.context.run(_Worker)
        first.context.run(worker.run, lambda: _llm("R1-worker"))
        first.finish()
        second = _Running(tmp_path, "R2")
        second.context.run(worker.run, lambda: _llm("R2-worker"))
        second.call("R2")
        second.finish()
        worker.stop()
        assert _tags(second.dir) == ["R2"]
        assert _wire(second.dir) == "scoped-truncated"
        assert _unattributed(second.dir) == 1

    def test_an_asyncio_consumer_task_from_an_earlier_run(self, tmp_path: Path) -> None:
        async def drive() -> list[Path]:
            jobs: asyncio.Queue[tuple[str, asyncio.Future[None]]] = asyncio.Queue()

            async def consume() -> None:
                while True:
                    tag, done = await jobs.get()
                    _llm(tag)
                    done.set_result(None)

            consumer: asyncio.Task[None] | None = None
            dirs = []
            for name in ("R1", "R2"):
                cap = _capture(tmp_path, name)
                consumer = consumer or asyncio.create_task(consume())
                done = asyncio.get_running_loop().create_future()
                await jobs.put((f"{name}-queued", done))
                await done
                _llm(name)
                cap.finish()
                dirs.append(cap.cap_dir)
            assert consumer is not None
            consumer.cancel()
            return dirs

        _, second = asyncio.run(drive())
        assert _tags(second) == ["R2"]
        assert _wire(second) == "scoped-truncated"
        assert _unattributed(second) == 1

    def test_a_worker_thread_from_an_inner_run(self, tmp_path: Path) -> None:
        outer = _Running(tmp_path, "O")
        inner_dir: list[Path] = []

        def body() -> None:
            inner = _capture(tmp_path, "I")
            inner_dir.append(inner.cap_dir)
            worker = _Worker()
            worker.run(lambda: _llm("I-worker"))
            inner.finish()
            worker.run(lambda: _llm("O-worker"))
            _llm("O")
            worker.stop()

        outer.context.run(body)
        outer.finish()
        # The worker was started inside the inner run, which the outer run overlaps: its call is
        # nobody's while the outer run is live, and nobody's once the inner has ended (the outer
        # run is not given it).
        assert _tags(inner_dir[0]) == []
        assert _tags(outer.dir) == ["O"]
        assert _wire(outer.dir) == "scoped-truncated"
        assert _unattributed(outer.dir) == 2

    def test_an_inner_run_released_from_another_context(self, tmp_path: Path) -> None:
        outer = _Running(tmp_path, "O")

        def body() -> None:
            inner = _capture(tmp_path, "I")
            contextvars.Context().run(inner.finish)
            _llm("O")

        outer.context.run(body)
        outer.finish()
        assert _tags(outer.dir) == []
        assert _wire(outer.dir) == "scoped-truncated"
        assert _unattributed(outer.dir) == 1

    def test_a_thread_started_under_an_ended_inner_run(self, tmp_path: Path) -> None:
        outer = _Running(tmp_path, "O")

        def body() -> None:
            inner = _capture(tmp_path, "I")
            contextvars.Context().run(inner.finish)
            thread = threading.Thread(target=_llm, args=("whose",))
            thread.start()
            thread.join(_TIMEOUT)

        outer.context.run(body)
        outer.finish()
        assert _tags(outer.dir) == []
        assert _unattributed(outer.dir) == 1

    def test_a_run_with_no_recorder_is_still_marked(self, tmp_path: Path) -> None:
        """Nothing to count with: the marker is then the only sign of the gap."""
        with patch.object(hooks, "_ensure_recorder", lambda _writer: None):
            a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        _native_thread(lambda: _llm("native"))
        a.finish()
        b.finish()
        assert _tags(a.dir) == []
        assert _wire(a.dir) == "scoped-truncated"

    def test_a_stream_step_that_hands_off_to_an_older_worker(self, tmp_path: Path) -> None:
        worker = _Worker()
        cap = _capture(tmp_path, "S")

        def steps() -> Iterator[int]:
            worker.run(lambda: _llm("S-worker"))
            yield 1
            _llm("S")

        list(guard_iterator(steps(), Closer(cap), _flag))
        worker.stop()
        assert _tags(cap.cap_dir) == ["S"]
        assert _wire(cap.cap_dir) == "scoped-truncated"

    def test_a_record_the_disk_refused(self, tmp_path: Path) -> None:
        run = _Running(tmp_path, "A")
        with patch("novafabric.capture.capsule.append_line", side_effect=OSError("disk full")):
            run.call("A1")
        run.finish()
        assert _wire(run.dir) == "scoped-truncated"

    def test_a_finished_runs_job_on_an_older_worker_is_nobodys(
        self, tmp_path: Path
    ) -> None:
        """B enqueued it, B ended, A alone is open when it runs: A does not get it."""
        worker, gate = _Worker(), threading.Event()
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker.submit(lambda: gate.wait(_TIMEOUT))
        job = b.context.run(worker.submit, lambda: _llm("B-job"))
        b.finish()
        gate.set()
        assert job.wait(_TIMEOUT)
        a.call("A1")
        a.finish()
        worker.stop()
        assert _tags(a.dir) == ["A1"]
        assert _unattributed(a.dir) == 1
        assert _wire(a.dir) == "scoped-truncated"

    def test_an_unscoped_record_marks_a_capture_that_never_overlapped(
        self, tmp_path: Path
    ) -> None:
        run = _Running(tmp_path, "A")
        _native_thread(lambda: _llm("whose"))
        run.finish()
        assert _wire(run.dir) == "scoped-truncated"
        assert _unattributed(run.dir) == 1

    def test_a_scoped_record_marks_nothing(self, tmp_path: Path) -> None:
        run = _Running(tmp_path, "A")
        run.call("A1")
        run.finish()
        assert _wire(run.dir) == "installed"
        assert not (run.dir / "capture-health.json").exists()

    def test_a_whole_process_capture_is_not_marked(self, tmp_path: Path) -> None:
        writer = CapsuleWriter("run", tmp_path)
        writer.open()
        token = hooks.install_all(writer=writer, parent_span_id="p", process_wide=True)
        _native_thread(lambda: _llm("native"))
        assert hooks.wire_capture_state(token) == "installed"
        hooks.uninstall_all(token)

    def test_nothing_is_written_after_the_marker_is_read(self, tmp_path: Path) -> None:
        run = _Running(tmp_path, "A")
        token = run.cap.hook_token
        assert hooks.wire_capture_state(token, final=True) == "installed"
        run.call("late")
        _native_thread(lambda: _llm("late-native"))
        run.finish()
        assert _tags(run.dir) == []
        assert _records(run.dir, "network_events.jsonl") == []


class TestPluginsThatHoldACapsulePath:
    @staticmethod
    def _plugin(monkeypatch: pytest.MonkeyPatch, *, lazy: bool) -> SimpleNamespace:
        from novafabric.capture.hooks import _plugin

        target = SimpleNamespace(fire=lambda _tag: None)
        quiet = target.fire

        class PathPlugin:
            def __init__(self, writer: Any, parent_span_id: str) -> None:
                self.writer = writer
                self.path = None if lazy else writer.capsule_dir

            def install(self) -> None:
                def fire(tag: str) -> None:
                    try:
                        self.path = self.path or self.writer.capsule_dir
                    except RuntimeError:
                        return
                    with (self.path / "plugin.txt").open("a") as stream:
                        stream.write(tag + "\n")

                target.fire = fire

            def uninstall(self) -> None:
                target.fire = quiet

        found = _plugin.DiscoveredHook(_plugin.HookPluginInfo("path"), PathPlugin, "x:y")
        monkeypatch.setattr(_plugin, "discover_plugin_hooks", lambda: [found])
        return target

    @pytest.mark.parametrize("lazy", [False, True], ids=["cached-at-install", "asked-later"])
    def test_it_never_writes_one_runs_data_into_anothers_capsule(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lazy: bool
    ) -> None:
        target = self._plugin(monkeypatch, lazy=lazy)
        a = _Running(tmp_path, "A")
        a.context.run(lambda: target.fire("A"))
        b = _Running(tmp_path, "B")
        b.context.run(lambda: target.fire("B-beside-A"))
        a.finish()
        b.context.run(lambda: target.fire("B-after-A"))
        b.finish()
        assert (a.dir / "plugin.txt").read_text().split() == ["A"]
        assert not (b.dir / "plugin.txt").exists() or "A" not in (
            b.dir / "plugin.txt").read_text().split()
        assert _wire(a.dir) == "scoped-truncated"
        assert _wire(b.dir) == "scoped-truncated"

    def test_asking_while_two_runs_are_open_never_raises_into_the_caller(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Fail-open: a plugin's wrapper runs inside the workload's own call."""
        from novafabric.capture.hooks import _plugin

        asked: list[Path] = []
        target = SimpleNamespace(fire=lambda: None)

        class Unguarded:
            def __init__(self, writer: Any, parent_span_id: str) -> None:
                self.writer = writer

            def install(self) -> None:
                def fire() -> None:
                    asked.append(self.writer.capsule_dir)
                    with (asked[-1] / "plugin.txt").open("a") as stream:
                        stream.write("x\n")

                target.fire = fire

            def uninstall(self) -> None:
                target.fire = lambda: None

        found = _plugin.DiscoveredHook(_plugin.HookPluginInfo("path"), Unguarded, "x:y")
        monkeypatch.setattr(_plugin, "discover_plugin_hooks", lambda: [found])

        a = _Running(tmp_path, "A")
        b = _Running(tmp_path, "B")
        a.context.run(target.fire)
        a.finish()
        b.finish()
        assert asked and asked[0] not in (a.dir, b.dir)
        assert not (a.dir / "plugin.txt").exists()
        assert not (b.dir / "plugin.txt").exists()
        assert _wire(a.dir) == "scoped-truncated"
        assert _wire(b.dir) == "scoped-truncated"


_FORK_SCRIPT = textwrap.dedent(
    """
    import json, os, signal, sys, threading
    from pathlib import Path

    import httpx

    import novafabric.capture.hooks._httpx as httpx_hook
    from novafabric.capture import hooks
    from novafabric.capture.capsule import CapsuleWriter

    root = Path(sys.argv[1])
    entered, gate = threading.Event(), threading.Event()
    real_install = httpx_hook.HttpxHook.install

    patched_first = sys.argv[2] == "after"

    def slow_install(self):
        if patched_first:
            real_install(self)
        if threading.current_thread().name == "installer":
            entered.set()
            gate.wait(30)
        if not patched_first:
            real_install(self)

    httpx_hook.HttpxHook.install = slow_install

    def writer(name):
        made = CapsuleWriter(name, root)
        made.open()
        return made

    def install():
        hooks.uninstall_all(hooks.install_all(writer=writer("p"), parent_span_id="p"))

    installer = threading.Thread(target=install, name="installer")
    installer.start()
    assert entered.wait(10)
    pid = os.fork()
    if pid == 0:
        signal.alarm(10)
        child = writer("child")
        token = hooks.install_all(writer=child, parent_span_id="c")
        transport = httpx.MockTransport(lambda _r: httpx.Response(200, json={"choices": []}))
        with httpx.Client(transport=transport) as client:
            client.post("https://api.openai.com/v1/chat/completions",
                        json={"model": "m", "messages": []})
        calls = child.capsule_dir / "model-calls.jsonl"
        depth, send = 0, httpx.Client.send
        while hasattr(send, "__wrapped__"):
            depth, send = depth + 1, send.__wrapped__
        print(json.dumps({
            "layers": depth,
            "state": hooks.wire_capture_state(token),
            "calls": len(calls.read_text().splitlines()) if calls.exists() else 0,
        }), flush=True)
        os._exit(0)
    _, status = os.waitpid(pid, 0)
    gate.set()
    installer.join(30)
    sys.exit(0 if status == 0 else 1)
    """
)


class TestForkDuringInstall:
    @pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
    @pytest.mark.parametrize("moment", ["before", "after"], ids=["unpatched", "patched"])
    def test_the_child_neither_hangs_nor_claims_a_whole_stream(
        self, tmp_path: Path, moment: str
    ) -> None:
        done = subprocess.run(
            [sys.executable, "-W", "ignore::DeprecationWarning", "-c", _FORK_SCRIPT,
             str(tmp_path), moment],
            capture_output=True, text=True, timeout=60,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)},
        )
        assert done.returncode == 0, f"the child hung or failed: {done.stderr[-800:]}"
        child = json.loads(done.stdout.strip().splitlines()[-1])
        assert child["calls"] == 1
        assert child["layers"] == 1
        assert child["state"] == "scoped-truncated"


# --------------------------------------------------------------------------- #
# The collector runs finalisers anywhere, inside a capture's own locks too
# --------------------------------------------------------------------------- #

def _join_deferred() -> None:
    assert _locks.drain_deferred(_TIMEOUT), "a deferred finaliser never finished"


def _record_call(tag: str) -> Callable[..., None]:
    """What a stream's end does: write one record through the context's writer."""

    def write(*_args: Any, **_kwargs: Any) -> None:
        er.get_current_writer(None).append_model_call({"request": f"tag:{tag};"})

    return write


class TestFinalisersNeverBlock:
    def test_a_stream_collected_inside_the_registry_lock_does_not_deadlock_a_release(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One thread places a record; its collector ends a stream of A as A is released."""
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        capture = hooks._lifecycle.get(a.cap.hook_token)
        assert capture is not None

        class _Body(httpx.SyncByteStream):
            def __iter__(self) -> Iterator[bytes]:
                yield b"data: {}\n\n"
                yield b"data: [DONE]\n\n"

        def abandon() -> None:
            response = httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=_Body())
            client = httpx.Client(transport=httpx.MockTransport(lambda _request: response))
            body = {"model": "m", "stream": True,
                    "messages": [{"role": "user", "content": "tag:abandoned;"}]}
            sent = client.send(client.build_request("POST", _URL, json=body), stream=True)
            cycle: list[Any] = [sent, client]
            cycle.append(cycle)

        gc.disable()
        try:
            a.context.run(abandon)
            inside, closing = threading.Event(), threading.Event()
            placing = hooks._lifecycle._process_capture

            def place_and_collect(live: Any) -> Any:
                if threading.current_thread().name == "placer" and not inside.is_set():
                    inside.set()  # the registry lock is held here
                    closing.wait(_TIMEOUT)
                    time.sleep(0.2)  # the release is now waiting for this lock
                    gc.collect()
                return placing(live)

            close = capture.close

            def close_once_placing() -> None:
                inside.wait(_TIMEOUT)
                closing.set()
                close()

            monkeypatch.setattr(hooks._lifecycle, "_process_capture", place_and_collect)
            monkeypatch.setattr(capture, "close", close_once_placing)
            release = threading.Thread(target=a.finish, daemon=True)
            placer = threading.Thread(
                target=hooks._lifecycle.place, args=("model-calls.jsonl",),
                name="placer", daemon=True)
            release.start()
            placer.start()
            placer.join(_TIMEOUT)
            release.join(_TIMEOUT)
            assert not placer.is_alive() and not release.is_alive(), "deadlock"
        finally:
            gc.enable()
        _join_deferred()
        b.call("B-after")
        b.finish()
        assert _tags(b.dir) == ["B-after"]
        assert "abandoned" in _tags(a.dir) or _wire(a.dir) == "scoped-truncated"

    def test_a_close_does_not_wait_for_the_registry_while_holding_its_capture(
        self, tmp_path: Path
    ) -> None:
        run = _Running(tmp_path, "A")
        capture = hooks._lifecycle.get(run.cap.hook_token)
        assert capture is not None
        with hooks._lifecycle.LOCK:
            closer = threading.Thread(target=capture.close, daemon=True)
            closer.start()
            closer.join(0.5)
            assert closer.is_alive(), "close() did not need the registry"
            free = capture.lock.acquire(timeout=1.0)
            if free:
                capture.lock.release()
        closer.join(_TIMEOUT)
        assert free, "close() held the capture's lock while waiting for the registry"
        run.finish()

    @pytest.mark.parametrize(
        "kind", ["stream", "async-stream", "body", "async-body", "urllib3"])
    @pytest.mark.parametrize("holding", ["registry", "capture", "recorder", "layer", "bindings"])
    def test_a_finaliser_inside_a_capture_lock_hands_its_work_on(
        self, tmp_path: Path, kind: str, holding: str
    ) -> None:
        run = _Running(tmp_path, "A")
        capture = hooks._lifecycle.get(run.cap.hook_token)
        assert capture is not None and capture.recorder is not None
        lock = {
            "registry": hooks._lifecycle.LOCK,
            "capture": capture.lock,
            "recorder": capture.recorder._lock,
            "layer": hooks._LAYER_LOCK,
            "bindings": er._binding_lock,
        }[holding]
        dying = run.context.run(_dying_stream, kind)
        held, let_go, done = threading.Event(), threading.Event(), threading.Event()

        # What the finaliser needs is busy elsewhere. Holding a capture's lock, the other
        # way round a cycle is through the registry.
        busy = hooks._lifecycle.LOCK if holding == "capture" else capture.lock

        def another_writer() -> None:
            with busy:
                held.set()
                let_go.wait(_TIMEOUT)

        def collect_while_holding() -> None:
            with lock:
                dying.clear()  # the last reference: the finaliser runs here, now
                done.set()

        threading.Thread(target=another_writer, daemon=True).start()
        assert held.wait(_TIMEOUT)
        collector = threading.Thread(target=collect_while_holding, daemon=True)
        collector.start()
        returned = done.wait(2.0)
        let_go.set()
        collector.join(_TIMEOUT)
        assert returned, "the finaliser waited for a lock"
        _join_deferred()
        run.finish()
        assert _tags(run.dir) == ["dying"]

    @pytest.mark.parametrize("kind", ["closer", "agent-generator"])
    def test_a_run_released_by_the_collector_inside_a_lock_does_not_block_it(
        self, tmp_path: Path, kind: str
    ) -> None:
        from novafabric.sdk.agent import agent

        other = _Running(tmp_path, "other")
        capture = hooks._lifecycle.get(other.cap.hook_token)
        assert capture is not None
        store = tmp_path / kind
        dying: list[Any] = []
        if kind == "closer":
            class _Stream:
                """Stands for the response object the caller drops."""

            def start() -> None:
                cap = _capture(store, "dropped")
                stream = _Stream()
                close_when_collected(stream, Closer(cap))
                dying.append(stream)
        else:
            @agent(name="g", version="1", capsule_dir=store)
            def generate() -> Iterator[int]:
                yield 1
                yield 2

            def start() -> None:
                stream = generate()
                next(stream)
                dying.append(stream)
        contextvars.Context().run(start)
        theirs, = [c for c in hooks._lifecycle.live_captures() if c is not capture]
        held, let_go, done = threading.Event(), threading.Event(), threading.Event()

        def another_writer() -> None:
            with theirs.lock:
                held.set()
                let_go.wait(_TIMEOUT)

        def collect_while_holding() -> None:
            with hooks._lifecycle.LOCK:
                dying.clear()
                done.set()

        threading.Thread(target=another_writer, daemon=True).start()
        assert held.wait(_TIMEOUT)
        threading.Thread(target=collect_while_holding, daemon=True).start()
        returned = done.wait(2.0)
        let_go.set()
        assert returned, "the release ran inside the registry lock and waited"
        _join_deferred()
        directory, = [p for p in store.iterdir() if p.is_dir()]
        assert (directory / "capsule.yaml").exists()
        other.finish()

    def test_a_finaliser_that_cannot_hand_its_work_on_says_so(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = _Running(tmp_path, "A")
        dying = run.context.run(_dying_stream, "stream")

        def refuse(*_args: Any) -> None:
            raise RuntimeError("can't start new thread at interpreter shutdown")

        with monkeypatch.context() as patched:
            patched.setattr(_locks, "_queue", queue.SimpleQueue())
            patched.setattr(_locks, "_worker_token", _thread.allocate_lock())
            patched.setattr(_locks._thread, "start_new_thread", refuse)
            with hooks._lifecycle.LOCK:
                dying.clear()
        run.finish()
        assert _wire(run.dir) == "scoped-truncated"


def _dying_stream(kind: str) -> list[Any]:
    """One recording object of *kind*, held only by the returned list."""
    from novafabric.capture.hooks import _httpx, _sdk_streams, _urllib3

    accumulator = SimpleNamespace(response=dict, add=lambda _item: None)
    write = _record_call("dying")
    if kind in ("stream", "async-stream"):
        cls = (_sdk_streams.RecordingStream if kind == "stream"
               else _sdk_streams.AsyncRecordingStream)
        return [cls(iter(()), accumulator, write)]
    if kind in ("body", "async-body"):
        state = _sdk_streams._StreamState(accumulator, write)
        sync, asynchronous = _httpx._make_stream_wrappers(httpx)  # type: ignore[misc]
        cls = sync if kind == "body" else asynchronous
        return [cls(None, _httpx._WireTeeSink(state))]

    class _Response:
        def read(self) -> bytes:
            return b""

    response = _Response()
    state = _sdk_streams._StreamState(accumulator, write)

    def finish(complete: bool, error: BaseException | None = None) -> None:
        state.finish(complete, error)

    assert _urllib3._shadow_body_reads(response, lambda _data: None, finish)
    return [response]
