"""The lock invariant of capture/_locks.py.

A garbage collection runs finalisers on any thread, inside any critical section. These tests
start one on purpose inside every capture lock, with a dropped object of every kind that
ends a capture or writes a record, and fail in bounded time if anything waits for ever.
"""

from __future__ import annotations

import _thread
import ast
import contextlib
import contextvars
import gc
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import ulid

import novafabric
from capture.test_hook_lifecycle import (
    _TIMEOUT,
    _capture,
    _dying_stream,
    _llm,
    _Running,
    _tags,
)
from capture.test_scope_rules import (
    _adapter_run,
    _agent_run,
    _async_with_run,
    _graph_run,
    _httpx_call,
    _langchain_tool_call,
    _openai_trace_run,
    _tool_hook,
)
from novafabric.adapters._streaming import (
    Closer,
    close_when_collected,
    guard_async_iterator,
    guard_iterator,
)
from novafabric.capture import _locks, hooks
from novafabric.capture import event_recorder as er
from novafabric.capture._ulid import new_ulid
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import _fail_open, _lifecycle, _sdk_streams, _threads


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    monkeypatch.delenv(hooks.STRICT_ENV_VAR, raising=False)
    hooks.uninstall_all()
    gc.collect()
    gc.disable()
    yield
    gc.enable()
    assert _locks.drain_deferred(_TIMEOUT)
    hooks.uninstall_all()


#: Every kind of capture lock: ``(the dropped object's capture, another one) -> lock``.
_REGIONS: dict[str, Callable[[Any, Any], Any]] = {
    "registry": lambda _mine, _other: _lifecycle.LOCK,
    "own-capture": lambda mine, _other: mine.lock,
    "other-capture": lambda _mine, other: other.lock,
    "recorder": lambda mine, _other: mine.recorder._lock,
    "capsule-writer": lambda mine, _other: mine.writer._lock,
    "layer": lambda _mine, _other: hooks._LAYER_LOCK,
    "hook-owner": lambda _mine, _other: hooks._HOOK_OWNER_LOCK,
    "bindings": lambda _mine, _other: er._binding_lock,
    "singleton": lambda _mine, _other: er._singleton_lock,
    "warned": lambda _mine, _other: _fail_open._warned_lock,
    "late-drops": lambda _mine, _other: _sdk_streams._late_drops_lock,
    "thread-patch": lambda _mine, _other: _threads._lock,
}


# --------------------------------------------------------------------------- #
# one dropped object of every kind, each held only by the returned list
# --------------------------------------------------------------------------- #


def _coroutine(start: Callable[[Path], Any]) -> Callable[[Path, pytest.MonkeyPatch], list[Any]]:
    def make(root: Path, _monkeypatch: pytest.MonkeyPatch) -> list[Any]:
        context = contextvars.Context()
        coroutine = context.run(start, root)
        context.run(coroutine.send, None)
        return [coroutine]

    return make


def _adapter_stream(root: Path, _monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    def start() -> Any:
        closer = Closer(_capture(root, "stream"))
        stream = guard_iterator(iter((1, 2)), closer, contextvars.ContextVar("f", default=False))
        close_when_collected(stream, closer)
        next(stream)
        return stream

    return [contextvars.Context().run(start)]


def _adapter_async_stream(root: Path, _monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    async def items() -> Any:
        yield 1
        yield 2

    def start() -> Any:
        closer = Closer(_capture(root, "async-stream"))
        stream = guard_async_iterator(
            items(), closer, contextvars.ContextVar("f", default=False))
        close_when_collected(stream, closer)
        with pytest.raises(StopIteration):
            stream.__anext__().send(None)
        return stream

    return [contextvars.Context().run(start)]


def _wire_stream(kind: str) -> Callable[[Path, pytest.MonkeyPatch], list[Any]]:
    def make(root: Path, _monkeypatch: pytest.MonkeyPatch) -> list[Any]:
        return _Running(root, "wire").context.run(_dying_stream, kind)

    return make


def _http_call(root: Path, _monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    run = _Running(root, "call")
    coroutine = run.context.run(_httpx_call, _lifecycle.LayerWriter())
    run.context.run(coroutine.send, None)
    return [coroutine]


def _tool_seam_call(root: Path, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    run = _Running(root, "tool")
    coroutine = run.context.run(_langchain_tool_call, _tool_hook("langchain"), monkeypatch)
    run.context.run(coroutine.send, None)
    return [coroutine]


class _ReleasesWhenCollected:
    """A caller capture knows nothing about: its ``__del__`` releases a run."""

    def __init__(self, token: str) -> None:
        self.token = token

    def __del__(self) -> None:
        hooks.uninstall_all(self.token)


def _unknown_finaliser(root: Path, _monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    return [_ReleasesWhenCollected(_Running(root, "unknown").cap.hook_token)]


_KINDS: dict[str, Callable[[Path, pytest.MonkeyPatch], list[Any]]] = {
    "adapter": _coroutine(_adapter_run),
    "agent": _coroutine(_agent_run),
    "graph": _coroutine(_graph_run),
    "async-with": _coroutine(_async_with_run),
    "openai-trace": _coroutine(_openai_trace_run),
    "adapter-stream": _adapter_stream,
    "adapter-async-stream": _adapter_async_stream,
    "sdk-stream": _wire_stream("stream"),
    "sdk-async-stream": _wire_stream("async-stream"),
    "body": _wire_stream("body"),
    "async-body": _wire_stream("async-body"),
    "urllib3": _wire_stream("urllib3"),
    "http-call": _http_call,
    "tool-call": _tool_seam_call,
    "unknown-finaliser": _unknown_finaliser,
}


def _dropped(
    tmp_path: Path, kind: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[Any], Any, Any]:
    """The object, its capture and another live one."""
    other = _Running(tmp_path / "other", "other")
    theirs = _lifecycle.get(other.cap.hook_token)
    box = _KINDS[kind](tmp_path / kind, monkeypatch)
    mine, = [c for c in _lifecycle.live_captures() if c is not theirs]
    return box, mine, theirs


def _abandon(box: list[Any]) -> None:
    """Leave the object to the collector alone."""
    cycle: list[Any] = [box.pop()]
    cycle.append(cycle)


#: A collection that hangs is told from a slow one by this, not by how long it took: it is
#: far above what a collection takes on a loaded machine (about 8 s with 10 million live objects
#: and 3 busy processes per core) and far below the test timeout.
_COLLECTION_BACKSTOP = 30.0


@pytest.mark.parametrize("kind", list(_KINDS))
@pytest.mark.parametrize("region", list(_REGIONS))
def test_a_collection_inside_a_capture_lock_waits_for_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, region: str, kind: str
) -> None:
    box, mine, theirs = _dropped(tmp_path, kind, monkeypatch)
    target = _REGIONS[region](mine, theirs)
    rest = [lock for name, get in _REGIONS.items()
            if (lock := get(mine, theirs)) is not target]
    inside, others_taken, done = threading.Event(), threading.Event(), threading.Event()
    # What the collecting thread's own acquisitions of a capture lock came to. Time does not
    # tell a finaliser that waited from a collection that was slow (a collection walks every
    # live object, and a loaded machine stretches it), so the locks keep count: every other
    # lock is held until this thread lets go, so a finaliser that waits can only give up.
    collecting: set[int] = set()
    gave_up: list[str] = []
    real_acquire = _locks.CaptureLock.acquire

    def counting_acquire(self: Any, blocking: bool = True, timeout: float = -1) -> bool:
        held = real_acquire(self, blocking, timeout)
        if blocking and not held and threading.get_ident() in collecting:
            gave_up.append(f"{timeout:g}")
        return held

    monkeypatch.setattr(_locks.CaptureLock, "acquire", counting_acquire)
    monkeypatch.setattr(_locks, "WAIT_S", 0.5)  # a finaliser that does wait fails fast

    def everyone_else() -> None:
        """Holds every other capture lock and waits for this one: the full cycle."""
        inside.wait(_TIMEOUT)
        taken = [lock for lock in rest if lock.acquire(timeout=_TIMEOUT)]
        others_taken.set()
        if target.acquire(timeout=_TIMEOUT):
            target.release()
        for lock in reversed(taken):
            lock.release()

    def collect_while_holding() -> None:
        collecting.add(threading.get_ident())
        with target:
            inside.set()
            others_taken.wait(_TIMEOUT)
            _abandon(box)
            gc.collect()
            done.set()

    threads = [threading.Thread(target=f, daemon=True)
               for f in (everyone_else, collect_while_holding)]
    for thread in threads:
        thread.start()
    returned = done.wait(_COLLECTION_BACKSTOP)  # only to fail a hang, never to judge speed
    for thread in threads:
        thread.join(_TIMEOUT)
    assert returned, "a collection inside a capture lock did not come back"
    assert gave_up == [], "a finaliser waited for a capture lock until it gave up"
    assert not any(t.is_alive() for t in threads)
    assert _locks.drain_deferred(_TIMEOUT)


@pytest.mark.parametrize("kind", list(_KINDS))
@pytest.mark.parametrize(
    "busy", ["registry", "own-capture", "recorder", "capsule-writer", "layer", "hook-owner",
             "bindings"])
def test_a_lock_capture_does_not_own_cannot_make_a_wait_permanent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, busy: str, kind: str
) -> None:
    """The collecting thread holds someone else's lock, so it cannot know to hand work on."""
    box, mine, theirs = _dropped(tmp_path, kind, monkeypatch)
    lock = _REGIONS[busy](mine, theirs)
    monkeypatch.setattr(_locks, "WAIT_S", 0.2)
    monkeypatch.setattr(_lifecycle, "CLOSE_WAIT_S", 0.2)
    foreign = threading.Lock()
    taken, foreign_taken, done = threading.Event(), threading.Event(), threading.Event()

    def holder_of_the_capture_lock() -> None:
        with lock:
            taken.set()
            foreign_taken.wait(_TIMEOUT)
            if foreign.acquire(timeout=30):
                foreign.release()

    def collect_while_holding_the_other() -> None:
        with foreign:
            foreign_taken.set()
            _abandon(box)
            gc.collect()
            done.set()

    holder = threading.Thread(target=holder_of_the_capture_lock, daemon=True)
    holder.start()
    assert taken.wait(_TIMEOUT)
    collector = threading.Thread(target=collect_while_holding_the_other, daemon=True)
    collector.start()
    returned = done.wait(15.0)
    holder.join(_TIMEOUT * 2)
    assert returned, "a wait for a capture lock had no bound"
    assert _locks.drain_deferred(_TIMEOUT)


def test_no_lock_of_capture_can_be_waited_for_without_a_bound() -> None:
    root = Path(novafabric.__file__).parent
    offenders = []
    for directory in ("capture", "adapters", "sdk"):
        for path in sorted((root / directory).rglob("*.py")):
            if path.name == "_locks.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                plain = (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name) and node.value.id == "threading"
                    and node.attr in {"Lock", "RLock", "Condition", "Semaphore"}
                ) or (
                    isinstance(node, ast.ImportFrom) and node.module == "threading"
                    and any(a.name in {"Lock", "RLock", "Condition"} for a in node.names)
                )
                if plain:
                    offenders.append(f"{path.relative_to(root)}:{node.lineno}")
    assert offenders == [], "use novafabric.capture._locks.CaptureLock"


@pytest.fixture
def _busy() -> Iterator[Callable[[Any], None]]:
    """Hold a lock on another thread for the rest of the test."""
    let_go = threading.Event()
    threads: list[threading.Thread] = []

    def hold(lock: Any) -> None:
        held = threading.Event()

        def run() -> None:
            with lock:
                held.set()
                let_go.wait(60)

        threads.append(threading.Thread(target=run, daemon=True))
        threads[-1].start()
        assert held.wait(_TIMEOUT)

    yield hold
    let_go.set()
    for thread in threads:
        thread.join(_TIMEOUT)


class TestGivingUpIsSaid:
    def test_a_block_is_entered_without_the_lock_and_told_so(
        self, monkeypatch: pytest.MonkeyPatch, _busy: Callable[[Any], None]
    ) -> None:
        monkeypatch.setattr(_locks, "WAIT_S", 0.1)
        lock = _locks.CaptureLock()
        with lock as held:
            assert held and _locks.holding()
        assert not _locks.holding()
        _busy(lock)
        with lock as held:
            assert not held and not _locks.holding()

    def test_a_record_that_cannot_be_written_in_time_is_a_loss(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _busy: Callable[[Any], None]
    ) -> None:
        run = _Running(tmp_path, "A")
        capture = _lifecycle.get(run.cap.hook_token)
        assert capture is not None
        monkeypatch.setattr(_locks, "WAIT_S", 0.1)
        _busy(capture.writer._lock)
        with pytest.raises(_locks.CaptureBusy):
            capture.writer._append("model-calls.jsonl", {})

    def test_a_run_that_cannot_get_the_layer_goes_on_uncaptured(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _busy: Callable[[Any], None]
    ) -> None:
        monkeypatch.setattr(hooks, "_INSTALL_WAIT_S", 0.1)
        _busy(hooks._LAYER_LOCK)
        cap = contextvars.Context().run(_capture, tmp_path, "A")
        assert cap.hook_token == ""
        assert not _lifecycle.live_captures()

    def test_a_release_that_cannot_get_the_layer_closes_the_capsule_and_is_retried(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = _Running(tmp_path, "A")
        capture = _lifecycle.get(run.cap.hook_token)
        assert capture is not None
        monkeypatch.setattr(_locks, "WAIT_S", 0.1)
        held, let_go = threading.Event(), threading.Event()

        def installing() -> None:
            with hooks._LAYER_LOCK:
                held.set()
                let_go.wait(_TIMEOUT)

        thread = threading.Thread(target=installing, daemon=True)
        thread.start()
        assert held.wait(_TIMEOUT)
        assert hooks.uninstall_all(run.cap.hook_token) is False
        assert not capture.live, "the capsule still takes records"
        let_go.set()
        thread.join(_TIMEOUT)
        monkeypatch.setattr(_locks, "WAIT_S", 5.0)
        assert _locks.drain_deferred(_TIMEOUT)
        assert not _lifecycle.live_captures()

    def test_work_stays_queued_when_the_worker_cannot_start(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ran: list[str] = []

        def refuse(*_args: Any) -> None:
            raise RuntimeError("can't start new thread")

        import queue

        with monkeypatch.context() as patched:
            patched.setattr(_locks, "_queue", queue.SimpleQueue())
            patched.setattr(_locks, "_worker_token", _thread.allocate_lock())
            patched.setattr(_locks._thread, "start_new_thread", refuse)
            _locks.defer(ran.append, "late")
            assert not ran
            patched.undo()
            _locks.start_worker()

    def test_a_record_made_by_an_unknown_finaliser_does_not_wait_for_ever(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _busy: Callable[[Any], None]
    ) -> None:
        run = _Running(tmp_path, "A")

        class _Calls:
            def __del__(self) -> None:
                run.context.run(_llm, "from-a-finaliser")

        monkeypatch.setattr(_locks, "WAIT_S", 0.1)
        _busy(_lifecycle.LOCK)
        done = threading.Event()

        def collect() -> None:
            _abandon([_Calls()])
            gc.collect()
            done.set()

        threading.Thread(target=collect, daemon=True).start()
        assert done.wait(15.0)


@contextlib.contextmanager
def _layer_busy() -> Iterator[None]:
    """The layer lock is held by another thread, as during a slow install."""
    held, let_go = threading.Event(), threading.Event()

    def installing() -> None:
        with hooks._LAYER_LOCK:
            held.set()
            let_go.wait(_TIMEOUT)

    thread = threading.Thread(target=installing, daemon=True)
    thread.start()
    assert held.wait(_TIMEOUT)
    try:
        yield
    finally:
        let_go.set()
        thread.join(_TIMEOUT)


class TestTheCallerOfADeferredRelease:
    def test_it_is_in_its_own_capture_again_at_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def body() -> Any:
            outer = _capture(tmp_path, "P")
            inner = _capture(tmp_path, "A")
            monkeypatch.setattr(_locks, "WAIT_S", 0.3)
            with _layer_busy():
                inner.finish()
                _llm("P-after")  # the outer run's own call, the release still queued
                monkeypatch.setattr(_locks, "WAIT_S", 5.0)
            assert _locks.drain_deferred(_TIMEOUT)
            _llm("P-later")
            outer.finish()
            return outer, inner

        outer, inner = contextvars.Context().run(body)
        assert _tags(outer.cap_dir) == ["P-after", "P-later"]
        assert _tags(inner.cap_dir) == []


class TestIdsAreMadeWithoutALock:
    def test_the_ulid_generator_lock_is_not_taken(self) -> None:
        made: list[str] = []
        maker = threading.Thread(target=lambda: made.append(new_ulid()), daemon=True)
        with ulid.default_generator.lock:
            maker.start()
            maker.join(5.0)
            assert made, "an id made by a release inside a collection would wait for ever"

    def test_they_are_ulids_of_now_and_still_increase_within_a_millisecond(self) -> None:
        before = time.time_ns() // 1_000_000
        made = [new_ulid() for _ in range(5000)]
        after = time.time_ns() // 1_000_000
        assert made == sorted(set(made))
        for value in (made[0], made[-1]):
            assert before <= ulid.ULID.from_str(value).milliseconds <= after


def _child(tmp_path: Path, script: str) -> tuple[str, Path]:
    """Run *script* to its end in a new interpreter; its stderr and the file it may write."""
    out = tmp_path / "written-at-exit"
    source = str(Path(novafabric.__file__).parents[1])  # the code under test, not another
    done = subprocess.run(
        [sys.executable, "-c", script, str(out)],
        env={**os.environ, "PYTHONPATH": source},
        capture_output=True, text=True, timeout=60, check=True,
    )
    return done.stderr, out


_PRELUDE = "import sys, time\nfrom novafabric.capture import _locks\n"


class TestAtExit:
    def test_a_slow_release_is_waited_for(self, tmp_path: Path) -> None:
        _stderr, out = _child(tmp_path, _PRELUDE + (
            "_locks.defer(lambda: (time.sleep(_locks.WAIT_S + 1), open(sys.argv[1], 'w')))\n"))
        assert out.exists()

    def test_work_it_hands_on_in_turn_is_waited_for(self, tmp_path: Path) -> None:
        _stderr, out = _child(tmp_path, _PRELUDE + (
            "def last():\n    time.sleep(0.5)\n    open(sys.argv[1], 'w')\n"
            "_locks.defer(lambda: (time.sleep(0.5), _locks.defer(last)))\n"))
        assert out.exists()

    def test_giving_up_is_said(self, tmp_path: Path) -> None:
        stderr, out = _child(tmp_path, _PRELUDE + (
            "_locks.EXIT_WAIT_S = 0.2\n"
            "_locks.defer(lambda: (time.sleep(5), open(sys.argv[1], 'w')))\n"))
        assert not out.exists()
        assert "may be incomplete" in stderr


    def test_it_does_not_wait_for_a_worker_that_cannot_start(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        def refuse(*_args: Any) -> None:
            raise RuntimeError("can't create new thread at interpreter shutdown")

        with monkeypatch.context() as patched:
            patched.setattr(_locks, "_queue", queue.SimpleQueue())
            patched.setattr(_locks, "_worker_token", _thread.allocate_lock())
            patched.setattr(_locks._thread, "start_new_thread", refuse)
            patched.setattr(_locks, "EXIT_WAIT_S", 30.0)
            _locks.defer(lambda: None)
            began = time.monotonic()
            _locks._drain_at_exit()
            assert time.monotonic() - began < 5.0
        assert "may be incomplete" in caplog.text


class _Fatal(BaseException):
    pass


class TestTheWorker:
    def test_it_outlives_a_job_that_raises_a_base_exception(self) -> None:
        def fatal() -> None:
            raise _Fatal

        _locks.defer(fatal)
        assert _locks.drain_deferred(_TIMEOUT)

    def test_only_one_is_started(self, monkeypatch: pytest.MonkeyPatch) -> None:
        started: list[Any] = []
        with monkeypatch.context() as patched:
            patched.setattr(_locks, "_queue", queue.SimpleQueue())
            patched.setattr(_locks, "_worker_token", _thread.allocate_lock())
            patched.setattr(
                _locks._thread, "start_new_thread", lambda *args: started.append(args))
            for _ in range(3):
                _locks.start_worker()
        assert len(started) == 1


def test_strict_mode_refuses_a_run_the_layer_is_too_busy_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = CapsuleWriter("a", tmp_path)
    writer.open()
    monkeypatch.setattr(hooks, "_INSTALL_WAIT_S", 0.1)
    with _layer_busy(), pytest.raises(hooks.ConcurrentCaptureRefused):
        hooks.install_all(writer=writer, parent_span_id="a", strict=True)
    assert not _lifecycle.live_captures()
