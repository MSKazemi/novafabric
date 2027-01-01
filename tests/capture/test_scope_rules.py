"""The rules for whose a record is (ADR-0224).

A record is a capture's only when the code that raised it carries that capture's scope.
The one exception is a ``nova capture`` child, whose capture covers the whole process.
Whatever cannot be recorded that way is discarded, and every capture it may have belonged
to says it is incomplete.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import contextvars
import dataclasses
import hashlib
import json
import logging
import multiprocessing.pool
import os
import subprocess
import sys
import threading
import types
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
import yaml

import novafabric
from capture.test_hook_lifecycle import (
    _TIMEOUT,
    _URL,
    _capsules,
    _capture,
    _health,
    _llm,
    _native_thread,
    _records,
    _response,
    _Running,
    _tags,
    _unattributed,
    _wire,
    _Worker,
)
from novafabric.capture import _locks, hooks, record
from novafabric.capture import event_recorder as er
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import _lifecycle

_SECRET = "s3cr3t-payload-never-in-diagnostics"


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    monkeypatch.delenv(hooks.STRICT_ENV_VAR, raising=False)
    hooks.uninstall_all()
    yield
    hooks.uninstall_all()


def _digest(capsule_dir: Path) -> str:
    """Every file of the capsule, names and bytes."""
    sha = hashlib.sha256()
    for path in sorted(p for p in capsule_dir.rglob("*") if p.is_file()):
        sha.update(str(path.relative_to(capsule_dir)).encode() + b"\0")
        sha.update(path.read_bytes() + b"\0")
    return sha.hexdigest()


def _guardrails(capsule_dir: Path) -> list[str]:
    return [r["guardrail_name"] for r in _records(capsule_dir, "guardrail_events.jsonl")]


def _whole_process(root: Path) -> tuple[CapsuleWriter, str]:
    """What the ``nova capture`` child installs."""
    writer = CapsuleWriter("process", root)
    writer.open()
    return writer, hooks.install_all(writer=writer, parent_span_id="p", process_wide=True)


class _Held:
    """A call that stays in flight until :meth:`finish`."""

    def __init__(self) -> None:
        self.entered, self.release = threading.Event(), threading.Event()

    def __call__(self, _request: httpx.Request) -> httpx.Response:
        self.entered.set()
        assert self.release.wait(_TIMEOUT)
        return _response()


# --------------------------------------------------------------------------- #
# 1. no scope, no record
# --------------------------------------------------------------------------- #


class TestNoScopeNoRecord:
    def test_a_thread_without_scope_is_not_recorded_into_the_only_capture(
        self, tmp_path: Path
    ) -> None:
        run = _Running(tmp_path, "A")
        _native_thread(lambda: _llm("whose"))
        run.call("A1")
        run.finish()
        assert _tags(run.dir) == ["A1"]
        assert _unattributed(run.dir) == 1
        assert _wire(run.dir) == "scoped-truncated"

    def test_the_record_api_follows_the_same_rule(self, tmp_path: Path) -> None:
        run = _Running(tmp_path, "A")
        _native_thread(lambda: record.guardrail("unscoped", "passed"))
        run.context.run(record.guardrail, "scoped", "passed")
        run.finish()
        assert _guardrails(run.dir) == ["scoped"]
        assert _unattributed(run.dir, "guardrail_events.jsonl") == 1
        assert _wire(run.dir) == "scoped-truncated"

    def test_a_job_queued_by_a_finished_run_reaches_no_capsule(self, tmp_path: Path) -> None:
        worker, gate = _Worker(), threading.Event()
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker.submit(lambda: gate.wait(_TIMEOUT))
        job = b.context.run(worker.submit, lambda: _llm("B-job"))
        b.finish()
        before = _digest(b.dir)
        gate.set()
        assert job.wait(_TIMEOUT)
        a.finish()
        worker.stop()
        assert _tags(a.dir) == []
        assert _digest(b.dir) == before
        assert _wire(a.dir) == "scoped-truncated"

    def test_every_live_capture_it_may_belong_to_is_marked_once(self, tmp_path: Path) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        _native_thread(lambda: _llm("whose"))
        a.finish()
        b.finish()
        for run in (a, b):
            assert _tags(run.dir) == []
            assert _unattributed(run.dir) == 1
            assert _wire(run.dir) == "scoped-truncated"


# --------------------------------------------------------------------------- #
# 2. a closed capture takes nothing, and its records go nowhere else
# --------------------------------------------------------------------------- #


class TestClosedCapsulesDoNotChange:
    def test_late_events_through_everything_a_caller_can_still_hold(
        self, tmp_path: Path
    ) -> None:
        a = _Running(tmp_path, "A")
        held_writer = a.context.run(er.get_current_writer)
        held_recorder = a.context.run(er.get_current_recorder)
        raw_writer = a.cap.writer
        a.finish()
        b = _Running(tmp_path, "B")
        before = _digest(a.dir)

        for writer in (held_writer, raw_writer):
            writer.append_model_call({"note": "tag:late;"})
            writer.append_tool_call({"note": "late"})
            writer.append_trace_span({"note": "late"})
            writer.append_jsonl("assets.jsonl", {"note": "late"})
            writer.write_text("replay.yaml", "late")
        held_recorder.record_network_event("GET", "https://example.invalid/", "example.invalid")
        a.context.run(_llm, "late-in-context")
        a.context.run(record.guardrail, "late", "passed")

        assert _digest(a.dir) == before
        b.finish()
        assert _tags(b.dir) == [] and _guardrails(b.dir) == []

    def test_a_writer_held_past_release_writes_nothing_where_nothing_seals(
        self, tmp_path: Path
    ) -> None:
        """A bare install and uninstall finalises nothing: release alone must stop it."""
        owner = CapsuleWriter("bare", tmp_path)
        owner.open()
        token = hooks.install_all(writer=owner, parent_span_id="p")
        held = er.get_current_writer()
        hooks.uninstall_all(token)
        before = _digest(owner.capsule_dir)
        held.append_model_call({"note": "tag:late;"})
        held.append_tool_call({"note": "late"})
        assert _digest(owner.capsule_dir) == before

    def test_a_writer_refuses_appends_once_finalisation_has_begun(
        self, tmp_path: Path
    ) -> None:
        from novafabric.capture import finalize

        a = _Running(tmp_path, "A")
        real = finalize.finalize_capsule

        def late_callback_during_finalisation(*args: Any, **kwargs: Any) -> Any:
            a.cap.writer.append_tool_call({"note": "late-callback"})
            return real(*args, **kwargs)

        with patch.object(finalize, "finalize_capsule", late_callback_during_finalisation):
            a.finish()
        assert _records(a.dir, "tool-calls.jsonl") == []

    def test_an_ended_scope_is_not_given_to_the_process_capture(self, tmp_path: Path) -> None:
        writer, token = _whole_process(tmp_path)
        inner = _Running(tmp_path, "I")
        stale = inner.context.run(contextvars.copy_context)
        inner.finish()
        stale.run(_llm, "late-inner")
        assert _tags(writer.capsule_dir) == []
        assert hooks.wire_capture_state(token) == "scoped-truncated"
        hooks.uninstall_all(token)

    def test_an_ended_scope_does_not_reach_a_recorder_set_by_someone_else(
        self, tmp_path: Path
    ) -> None:
        other = tmp_path / "other"
        other.mkdir()
        outside = er.EventRecorder(capsule_dir=other, run_id="o", capsule_id="o")
        a = _Running(tmp_path, "A")
        stale = a.context.run(contextvars.copy_context)
        a.finish()
        er.set_current_recorder(outside)
        try:
            stale.run(record.guardrail, "late", "passed")
        finally:
            er.set_current_recorder(None)
        assert _guardrails(other) == []


# --------------------------------------------------------------------------- #
# 3. worker threads of a known, live capture
# --------------------------------------------------------------------------- #


class TestWorkers:
    def test_a_pool_started_before_any_capture_records_each_item_for_its_sender(
        self, tmp_path: Path
    ) -> None:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(lambda: None).result(_TIMEOUT)  # the worker exists already
            a = _Running(tmp_path, "A")
            a.context.run(lambda: pool.submit(_llm, "A1")).result(_TIMEOUT)
            b = _Running(tmp_path, "B")
            b.context.run(lambda: pool.submit(_llm, "B1")).result(_TIMEOUT)
            pool.submit(_llm, "nobody").result(_TIMEOUT)
            a.finish()
            b.finish()
        assert _tags(a.dir) == ["A1"]
        assert _tags(b.dir) == ["B1"]

    def test_a_thread_pool_worker_keeps_no_binding_from_whoever_made_the_pool(
        self, tmp_path: Path
    ) -> None:
        a = _Running(tmp_path, "A")
        pool = a.context.run(multiprocessing.pool.ThreadPool, 1)
        b = _Running(tmp_path, "B")
        try:
            b.context.run(lambda: pool.apply_async(_llm, ("B-job",))).get(_TIMEOUT)
        finally:
            pool.close()
            pool.join()
        a.finish()
        b.finish()
        assert _tags(a.dir) == []
        assert _wire(b.dir) == "scoped-truncated"

    def test_a_thread_pool_worker_takes_no_scope_from_the_only_run_that_made_the_pool(
        self, tmp_path: Path
    ) -> None:
        a = _Running(tmp_path, "A")
        pool = a.context.run(multiprocessing.pool.ThreadPool, 1)
        try:  # somebody with no capture uses the pool while A, never overlapped, is live
            contextvars.Context().run(
                lambda: pool.apply_async(_llm, ("nobody",))).get(_TIMEOUT)
        finally:
            pool.close()
            pool.join()
        a.finish()
        assert _tags(a.dir) == []
        assert _wire(a.dir) == "scoped-truncated"

    def test_an_item_submitted_from_a_context_whose_run_ended_goes_to_nobody(
        self, tmp_path: Path
    ) -> None:
        outer = _Running(tmp_path, "O")

        def body() -> None:
            inner = _capture(tmp_path, "I")
            contextvars.Context().run(inner.finish)  # this context keeps the ended scope
            with ThreadPoolExecutor(1) as pool:
                pool.submit(_llm, "whose").result(_TIMEOUT)

        outer.context.run(body)
        outer.finish()
        assert _tags(outer.dir) == []
        assert _unattributed(outer.dir) == 1

    @pytest.mark.parametrize("started", ["before the captures", "inside the first"])
    def test_the_propagation_recipe(self, tmp_path: Path, started: str) -> None:
        """``contextvars.copy_context().run`` where the job is handed over."""
        worker = _Worker() if started == "before the captures" else None
        a = _Running(tmp_path, "A")
        worker = worker or a.context.run(_Worker)
        b = _Running(tmp_path, "B")

        def hand_over() -> None:
            context = contextvars.copy_context()
            worker.run(lambda: context.run(_llm, "B-job"))

        b.context.run(hand_over)
        a.finish()
        b.finish()
        worker.stop()
        assert _tags(b.dir) == ["B-job"]
        assert _tags(a.dir) == []

    def test_the_recipe_with_a_thread_pool(self, tmp_path: Path) -> None:
        with multiprocessing.pool.ThreadPool(1) as pool:
            a = _Running(tmp_path, "A")
            a.context.run(
                lambda: pool.apply(contextvars.copy_context().run, (_llm, "A1")))
            a.finish()
        assert _tags(a.dir) == ["A1"]
        assert _wire(a.dir) == "installed"


# --------------------------------------------------------------------------- #
# 4. the process capture of a `nova capture` child
# --------------------------------------------------------------------------- #


class TestProcessCapture:
    def test_its_unbound_threads_are_still_recorded(self, tmp_path: Path) -> None:
        writer, token = _whole_process(tmp_path)
        _native_thread(lambda: _llm("native"))
        _native_thread(lambda: record.guardrail("native", "passed"))
        assert hooks.wire_capture_state(token) == "installed"
        hooks.uninstall_all(token)
        assert _tags(writer.capsule_dir) == ["native"]
        assert _guardrails(writer.capsule_dir) == ["native"]

    def test_with_an_in_process_capture_inside_it(self, tmp_path: Path) -> None:
        writer, token = _whole_process(tmp_path)
        inner = _Running(tmp_path, "I")
        inner.call("inner")
        _native_thread(lambda: _llm("native"))
        inner.finish()
        _llm("after")
        hooks.uninstall_all(token)
        assert _tags(inner.dir) == ["inner"]
        assert _wire(inner.dir) == "scoped-truncated"  # the native call may be its own
        # The process capsule is not told of the inner run's calls (open question).
        assert _tags(writer.capsule_dir) == ["native", "after"]

    def test_after_an_inner_capture_is_released_from_another_thread(
        self, tmp_path: Path
    ) -> None:
        """The inner scope is left dead in this context: its calls go nowhere, and say so."""

        def scenario() -> None:
            writer, token = _whole_process(tmp_path)
            inner = _capture(tmp_path, "I")  # bound in this very context
            releaser = threading.Thread(target=contextvars.Context().run, args=(inner.finish,))
            releaser.start()
            releaser.join(_TIMEOUT)
            _llm("after")
            _native_thread(lambda: _llm("native"))
            assert hooks.wire_capture_state(token) == "scoped-truncated"
            hooks.uninstall_all(token)
            assert _tags(writer.capsule_dir) == ["native"]

        contextvars.Context().run(scenario)


# --------------------------------------------------------------------------- #
# 5 and 6. races, cancellation, and never "complete" with something missing
# --------------------------------------------------------------------------- #


class TestCallsInFlight:
    def test_a_call_still_open_at_release(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        held = _Held()
        run_in_scope = a.context.run(contextvars.copy_context).run
        thread = threading.Thread(target=run_in_scope, args=(_llm, "slow", held))
        thread.start()
        assert held.entered.wait(_TIMEOUT)
        a.finish()
        before = _digest(a.dir)
        held.release.set()
        thread.join(_TIMEOUT)
        assert _digest(a.dir) == before
        assert _wire(a.dir) == "scoped-truncated"
        assert _health(a.dir)["dropped_events"]["model-calls.jsonl"] == 1

    def test_an_unread_stream_at_release(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")

        def open_stream() -> tuple[httpx.Client, httpx.Response]:
            transport = httpx.MockTransport(
                lambda _r: httpx.Response(200, stream=httpx.ByteStream(b"data: {}\n\n")))
            client = httpx.Client(transport=transport)
            request = client.build_request("POST", _URL, json={"model": "m", "stream": True})
            return client, client.send(request, stream=True)

        client, response = a.context.run(open_stream)
        a.finish()
        before = _digest(a.dir)
        response.read()
        response.close()
        client.close()
        assert _digest(a.dir) == before
        # The call is recorded at release, as partial and saying the reply was not read.
        (call,) = _records(a.dir)
        assert call["status"] == "partial"
        assert "io.novafabric.response_not_recorded" in call["extensions"]
        assert call["gen_ai.response.choices"] == []
        assert _wire(a.dir) == "installed"

    def test_a_call_with_no_scope_still_open_at_release(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        held = _Held()
        thread = contextvars.Context()
        done = threading.Event()

        def call() -> None:
            thread.run(_llm, "whose", held)
            done.set()

        import _thread

        _thread.start_new_thread(call, ())
        assert held.entered.wait(_TIMEOUT)
        a.finish()
        held.release.set()
        assert done.wait(_TIMEOUT)
        assert _wire(a.dir) == "scoped-truncated"

    def test_a_tool_still_running_at_release(self, tmp_path: Path) -> None:
        entered, release = threading.Event(), threading.Event()

        @record.tool
        def slow() -> int:
            entered.set()
            assert release.wait(_TIMEOUT)
            return 1

        a = _Running(tmp_path, "A")
        run_in_scope = a.context.run(contextvars.copy_context).run
        thread = threading.Thread(target=run_in_scope, args=(slow,))
        thread.start()
        assert entered.wait(_TIMEOUT)
        a.finish()
        release.set()
        thread.join(_TIMEOUT)
        assert _records(a.dir, "tool-calls.jsonl") == []
        assert _wire(a.dir) == "scoped-truncated"

    def test_finished_calls_leave_no_mark(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        a.call("A1")
        with pytest.raises(httpx.ConnectError):
            a.context.run(_llm, "A2", _raising(httpx.ConnectError("down")))
        a.finish()
        assert _wire(a.dir) == "installed"

    def test_novafabrics_own_traffic_is_nobodys_loss(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        held, done = _Held(), threading.Event()

        def own_call() -> None:
            with er.suppressed_capture():
                _llm("own", held)
            done.set()

        import _thread

        _thread.start_new_thread(contextvars.Context().run, (own_call,))
        assert held.entered.wait(_TIMEOUT)
        a.finish()
        held.release.set()
        assert done.wait(_TIMEOUT)
        assert _wire(a.dir) == "installed"

    def test_a_stream_read_to_its_end_leaves_no_mark(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")

        def read_stream() -> None:
            transport = httpx.MockTransport(
                lambda _r: httpx.Response(200, stream=httpx.ByteStream(b"data: {}\n\n")))
            with httpx.Client(transport=transport) as client:
                with client.stream("POST", _URL, json={"model": "m", "stream": True}) as got:
                    got.read()

        a.context.run(read_stream)
        a.finish()
        assert len(_records(a.dir)) == 1
        assert _wire(a.dir) == "installed"

    def test_cancelling_one_run_leaves_the_other_alone(self, tmp_path: Path) -> None:
        async def drive() -> tuple[Path, Path]:
            entered = asyncio.Event()

            async def hang(_request: httpx.Request) -> httpx.Response:
                entered.set()
                await asyncio.sleep(_TIMEOUT)
                return _response()

            async def run_a(cap: Any) -> None:
                try:
                    async with httpx.AsyncClient(transport=httpx.MockTransport(hang)) as c:
                        await c.post(_URL, json={"model": "m", "messages": [
                            {"role": "user", "content": "tag:cancelled;"}]})
                finally:
                    cap.finish()

            async def start(name: str) -> Any:
                return _capture(tmp_path, name)

            async def capture_a() -> Path:
                cap = await start("A")
                task = asyncio.create_task(run_a(cap))
                await entered.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                return cap.cap_dir

            async def capture_b() -> Path:
                cap = await start("B")
                await entered.wait()
                _llm("B1")
                cap.finish()
                return cap.cap_dir

            a, b = await asyncio.gather(capture_a(), capture_b())
            return a, b

        a, b = asyncio.run(drive())
        assert _tags(b) == ["B1"]
        assert _tags(a) == ["cancelled"]
        assert [r["status"] for r in _records(a)] == ["error"]
        assert _wire(a) != "scoped-truncated"


class TestRaces:
    def test_a_record_that_resolved_its_writer_before_the_release(
        self, tmp_path: Path
    ) -> None:
        a = _Running(tmp_path, "A")
        writer = a.context.run(er.get_current_writer)
        capture = writer._capture
        resolved, go = threading.Event(), threading.Event()

        def late() -> None:
            resolved.set()
            assert go.wait(_TIMEOUT)
            writer.append_model_call({"note": "tag:late;"})

        thread = threading.Thread(target=late, daemon=True)
        thread.start()
        assert resolved.wait(_TIMEOUT)
        a.finish()
        before = _digest(a.dir)
        go.set()
        thread.join(_TIMEOUT)
        assert capture.live is False
        assert _digest(a.dir) == before

    def test_releases_racing_many_writers(self, tmp_path: Path) -> None:
        runs = [_Running(tmp_path, f"R{i}") for i in range(4)]
        stop, errors = threading.Event(), []

        def hammer(run: _Running, name: str) -> None:
            context = run.context.run(contextvars.copy_context)
            try:
                while not stop.is_set():
                    context.copy().run(_llm, name)
                    context.copy().run(record.guardrail, name, "passed")
                    stop.wait(0.01)  # leave the releasing thread room to finalise
            except BaseException as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        threads = [threading.Thread(target=hammer, args=(r, f"R{i}"), daemon=True)
                   for i, r in enumerate(runs)]
        for thread in threads:
            thread.start()
        stop.wait(0.3)
        for run in runs:
            run.finish()
        digests = [_digest(r.dir) for r in runs]
        stop.wait(0.2)
        stop.set()
        for thread in threads:
            thread.join(_TIMEOUT)
        assert errors == []
        assert digests == [_digest(r.dir) for r in runs]
        for index, run in enumerate(runs):
            assert set(_tags(run.dir)) <= {f"R{index}"}
            assert set(_guardrails(run.dir)) <= {f"R{index}"}

    def test_a_write_the_release_gave_up_waiting_for_is_declared(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(hooks._lifecycle, "CLOSE_WAIT_S", 0.2)
        a = _Running(tmp_path, "A")
        capture = hooks._lifecycle.get(a.cap.hook_token)
        assert capture is not None
        held, let_go = threading.Event(), threading.Event()

        def stuck() -> None:
            with capture.lock:
                held.set()
                let_go.wait(_TIMEOUT)

        thread = threading.Thread(target=stuck, daemon=True)
        thread.start()
        assert held.wait(_TIMEOUT)
        a.finish()
        let_go.set()
        thread.join(_TIMEOUT)
        assert _wire(a.dir) == "scoped-truncated"

    def test_a_call_that_ends_as_its_capture_closes_is_declared(
        self, tmp_path: Path
    ) -> None:
        """The record is refused and the call ends before the release has counted it."""
        a = _Running(tmp_path, "A")
        capture = hooks._lifecycle.get(a.cap.hook_token)
        assert capture is not None
        writer = a.context.run(er.get_current_writer)
        done = a.context.run(hooks._lifecycle.begin_call, "model-calls.jsonl")

        def end_the_call() -> None:
            writer.append_model_call({"note": "tag:late;"})
            done()

        capture.lock = _ThenAfterRelease(capture.lock, end_the_call)
        a.finish()
        assert _tags(a.dir) == []
        assert _wire(a.dir) == "scoped-truncated"

    def test_unscoped_records_while_captures_come_and_go(self, tmp_path: Path) -> None:
        stop, errors = threading.Event(), []

        def hammer() -> None:
            try:
                while not stop.is_set():
                    contextvars.Context().run(_llm, "nobody")
                    contextvars.Context().run(record.guardrail, "nobody", "passed")
                    stop.wait(0.01)
            except BaseException as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        first = _Running(tmp_path, "R0")
        import _thread

        finished = threading.Event()
        _thread.start_new_thread(lambda: (hammer(), finished.set()), ())
        runs = [first] + [_Running(tmp_path, f"R{i}") for i in range(1, 3)]
        for run in runs:
            run.finish()
        for index in range(3, 6):
            run = _Running(tmp_path, f"R{index}")
            runs.append(run)
            run.finish()
        stop.set()
        assert finished.wait(_TIMEOUT)
        assert errors == []
        for run in runs:
            assert _tags(run.dir) == []
            assert _guardrails(run.dir) == []

    def test_the_bookkeeping_of_calls_never_reaches_the_workload(
        self, tmp_path: Path
    ) -> None:
        a = _Running(tmp_path, "A")
        with patch.object(hooks._lifecycle, "_pending_targets", side_effect=RuntimeError("x")):
            a.call("A1")  # returns normally
        a.finish()
        assert _tags(a.dir) == ["A1"]


class _ThenAfterRelease:
    """A lock that runs *then* once, just after ``release()`` (not after ``with``)."""

    def __init__(self, inner: Any, then: Any) -> None:
        self._inner, self._then = inner, then

    def acquire(self, *args: Any, **kwargs: Any) -> bool:
        return bool(self._inner.acquire(*args, **kwargs))

    def _is_owned(self) -> bool:
        return bool(self._inner._is_owned())

    def release(self) -> None:
        self._inner.release()
        then, self._then = self._then, None
        if then is not None:
            then()

    def __enter__(self) -> Any:
        return self._inner.__enter__()

    def __exit__(self, *exc: Any) -> Any:
        return self._inner.__exit__(*exc)


def _raising(error: BaseException) -> Any:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise error

    return handler


# --------------------------------------------------------------------------- #
# 7. diagnostics carry no payload
# --------------------------------------------------------------------------- #


class TestDiagnosticsCarryNoPayload:
    def test_logs_and_health_hold_stream_names_and_counts_only(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG)
        a = _Running(tmp_path, "A")
        layer = hooks._lifecycle.LayerWriter()
        _native_thread(lambda: _llm(_SECRET))
        _native_thread(lambda: layer.append_jsonl(f"{_SECRET}.jsonl", {"v": _SECRET}))
        _native_thread(lambda: layer.write_text(f"{_SECRET}.txt", _SECRET))
        _native_thread(lambda: record.guardrail(_SECRET, "passed"))
        stale = a.context.run(contextvars.copy_context)
        a.finish()
        stale.run(_llm, _SECRET)
        health = json.dumps(_health(a.dir))
        assert _SECRET not in health
        assert _SECRET not in "\n".join(
            f"{r.getMessage()} {r.__dict__}" for r in caplog.records
            if r.name.startswith("novafabric"))
        assert _health(a.dir)["dropped_events"]["other"] == 2


# --------------------------------------------------------------------------- #
# every wrapper that records a call notes it while it is open
# --------------------------------------------------------------------------- #


def _chat_kwargs() -> dict[str, Any]:
    return {"json": {"model": "m", "messages": []}}


def _requests_sync(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._requests import RequestsHook

    prepared = SimpleNamespace(url=_URL, body=b"{}", method="POST", headers={})
    RequestsHook(writer, "p")._wrapped_send(prepared, original=lambda *_a, **_k: probe())


def _httpx_sync(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._httpx import HttpxHook

    request = httpx.Request("POST", _URL, **_chat_kwargs())
    HttpxHook(writer, "p")._wrapped_send(request, original=lambda *_a, **_k: probe())


def _httpx_async(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._httpx import HttpxHook

    async def original(*_args: Any, **_kwargs: Any) -> Any:
        return probe()

    request = httpx.Request("POST", _URL, **_chat_kwargs())
    asyncio.run(HttpxHook(writer, "p")._wrapped_send_async(request, original=original))


def _urllib3_sync(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._urllib3 import Urllib3Hook

    pool = SimpleNamespace(scheme="https", host="api.openai.com", port=443)
    Urllib3Hook(writer, "p")._wrapped_urlopen(
        pool, "POST", "/v1/chat/completions", original=lambda *_a, **_k: probe())


def _aiohttp_async(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._aiohttp import AiohttpHook

    async def original(*_args: Any, **_kwargs: Any) -> Any:
        return probe()

    asyncio.run(AiohttpHook(writer, "p")._wrapped_request("POST", _URL, original=original))


def _openai_sync(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._openai import OpenAIHook

    OpenAIHook(writer, "p")._intercept_surface("chat", lambda **_k: probe(), "", {})


def _openai_async(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._openai import OpenAIHook

    async def original(**_kwargs: Any) -> Any:
        return probe()

    asyncio.run(OpenAIHook(writer, "p")._intercept_async("chat", original, "", {}))


def _anthropic_sync(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._anthropic import AnthropicHook

    AnthropicHook(writer, "p")._intercept(lambda **_k: probe())


def _anthropic_async(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._anthropic import AnthropicHook

    async def original(**_kwargs: Any) -> Any:
        return probe()

    asyncio.run(AnthropicHook(writer, "p")._intercept_async(original, {}))


def _anthropic_helper(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._anthropic import AnthropicHook, _RecordingManager

    class _Inner:
        def __enter__(self) -> Any:
            return probe()

    _RecordingManager(_Inner(), AnthropicHook(writer, "p"), {}).__enter__()


def _anthropic_async_helper(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._anthropic import AnthropicHook, _AsyncRecordingManager

    class _Inner:
        async def __aenter__(self) -> Any:
            return probe()

    manager = _AsyncRecordingManager(_Inner(), AnthropicHook(writer, "p"), {})
    asyncio.run(manager.__aenter__())


def _mcp_tool(writer: Any, probe: Any) -> None:
    from novafabric.capture.hooks._mcp import MCPHook

    class _Session:
        async def call_tool(self, name: str, arguments: Any = None) -> Any:
            return probe()

    module = types.ModuleType("mcp.client.session")
    module.ClientSession = _Session  # type: ignore[attr-defined]
    with patch.dict(sys.modules, {"mcp.client.session": module}), patch(
        "mcp.client.session", module, create=True
    ):
        hook = MCPHook(writer, "p")
        hook.install()
        try:
            asyncio.run(_Session().call_tool("t", {}))
        finally:
            hook.uninstall()


def _record_tool_sync(writer: Any, probe: Any) -> None:
    @record.tool
    def act() -> None:
        probe()

    act()


def _record_tool_async(writer: Any, probe: Any) -> None:
    @record.tool
    async def act() -> None:
        probe()

    asyncio.run(act())


_WRAPPERS = [
    (_requests_sync, "model-calls.jsonl"),
    (_httpx_sync, "model-calls.jsonl"),
    (_httpx_async, "model-calls.jsonl"),
    (_urllib3_sync, "model-calls.jsonl"),
    (_aiohttp_async, "model-calls.jsonl"),
    (_openai_sync, "model-calls.jsonl"),
    (_openai_async, "model-calls.jsonl"),
    (_anthropic_sync, "model-calls.jsonl"),
    (_anthropic_async, "model-calls.jsonl"),
    (_anthropic_helper, "model-calls.jsonl"),
    (_anthropic_async_helper, "model-calls.jsonl"),
    (_mcp_tool, "tool-calls.jsonl"),
    (_record_tool_sync, "tool-calls.jsonl"),
    (_record_tool_async, "tool-calls.jsonl"),
]


@pytest.mark.parametrize(
    ("invoke", "stream"), _WRAPPERS, ids=[w.__name__.strip("_") for w, _ in _WRAPPERS])
def test_a_wrapper_notes_its_call_while_it_is_open(
    tmp_path: Path, invoke: Any, stream: str
) -> None:
    a = _Running(tmp_path, "A")
    capture = hooks._lifecycle.get(a.cap.hook_token)
    assert capture is not None
    seen: list[dict[str, int]] = []

    def probe() -> Any:
        seen.append(dict(capture.pending))
        return _response()

    a.context.run(lambda: invoke(er.get_current_writer(), probe))
    assert seen and seen[0].get(stream) == 1
    assert capture.pending == {}
    a.finish()


def test_the_layer_offers_no_capsule_directory_to_code_with_no_scope(tmp_path: Path) -> None:
    a = _Running(tmp_path, "A")
    layer = hooks._lifecycle.LayerWriter()
    found: list[Path] = []
    _native_thread(lambda: found.append(layer.capsule_dir))
    assert a.context.run(lambda: layer.capsule_dir) == a.dir
    a.finish()
    assert found[0] != a.dir
    assert _wire(a.dir) == "scoped-truncated"


# --------------------------------------------------------------------------- #
# the private directory handed to a plugin does not outlive the capture layer
# --------------------------------------------------------------------------- #


def _private_directory(root: Path) -> tuple[_Running, _Running, Path]:
    """Two live captures, and the directory the layer offers when neither is meant."""
    a, b = _Running(root, "A"), _Running(root, "B")
    layer = hooks._lifecycle.LayerWriter()
    path = a.context.run(lambda: layer.capsule_dir)
    assert path not in (a.dir, b.dir)
    (path / "left.txt").write_text(_SECRET)
    return a, b, path


def test_the_private_directory_goes_with_the_last_capture(tmp_path: Path) -> None:
    a, b, path = _private_directory(tmp_path)
    a.finish()
    assert path.is_dir()  # a plugin may still hold it
    b.finish()
    assert not path.exists()


def test_a_process_that_never_releases_still_removes_it_at_exit(tmp_path: Path) -> None:
    script = (
        "from novafabric.capture.hooks import _lifecycle\n"
        "path = _lifecycle._nowhere()\n"
        "(path / 'left.txt').write_text('x')\n"
        "print(path)\n"
    )
    source = str(Path(novafabric.__file__).parents[1])  # the tree under test
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=_TIMEOUT,
        check=True, env={**os.environ, "PYTHONPATH": source})
    assert not Path(done.stdout.strip()).exists()


def test_a_forked_child_does_not_remove_its_parents_directory(tmp_path: Path) -> None:
    a, b, path = _private_directory(tmp_path)
    with patch("os.getpid", return_value=-1):  # as seen from a child
        hooks._lifecycle.discard_private_directory()
    assert path.is_dir()
    a.finish()
    b.finish()


def _while_finalising(finish: Any, then: Any) -> None:
    """Run *then* from inside the finalisation that *finish* performs."""
    from novafabric.capture import finalize

    done: list[bool] = []

    def seal(*_args: Any) -> None:
        if not done:
            done.append(True)
            then()

    with patch.object(finalize, "seal_capsule", seal):
        finish()
    assert done, "the capture was not finalised through seal_capsule"


class TestInheritedScope:
    """A scope a thread holds only because it was started inside it."""

    def test_a_worker_of_a_finished_run_does_not_hide_a_later_runs_call(
        self, tmp_path: Path
    ) -> None:
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)
        a.finish()
        b = _Running(tmp_path, "B")
        b.context.run(worker.run, lambda: _llm("B-via-worker"))
        b.finish()
        worker.stop()
        assert _tags(a.dir) == _tags(b.dir) == []
        assert _wire(b.dir) == "scoped-truncated"
        assert _unattributed(b.dir) == 1

    def test_the_whole_process_capture_takes_a_finished_runs_worker(
        self, tmp_path: Path
    ) -> None:
        whole, token = _whole_process(tmp_path)
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)
        a.finish()
        worker.run(lambda: _llm("later"))
        worker.stop()
        hooks.uninstall_all(token)
        assert _tags(whole.capsule_dir) == ["later"]

    def test_a_pool_item_from_a_stale_worker_is_stale_too(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)
        a.finish()
        b = _Running(tmp_path, "B")
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker.run(lambda: pool.submit(_llm, "B-via-pool").result(_TIMEOUT))
        b.finish()
        worker.stop()
        assert _wire(b.dir) == "scoped-truncated"

    def test_a_worker_first_started_while_a_capsule_is_finalised(
        self, tmp_path: Path
    ) -> None:
        first, second = _Running(tmp_path, "R0"), _Running(tmp_path, "R1")
        box: list[_Worker] = []
        _while_finalising(second.finish, lambda: box.append(_Worker()))
        first.finish()
        later = _Running(tmp_path, "R2")
        later.context.run(box[0].run, lambda: _llm("R2-via-worker"))
        later.finish()
        box[0].stop()
        assert _wire(later.dir) == "scoped-truncated"
        assert _unattributed(later.dir) == 1

    def test_a_thread_of_a_running_finalisation_marks_nobody(self, tmp_path: Path) -> None:
        first, second = _Running(tmp_path, "R0"), _Running(tmp_path, "R1")

        def helper() -> None:
            thread = threading.Thread(target=_llm, args=("novafabric-own",))
            thread.start()
            thread.join(_TIMEOUT)

        _while_finalising(second.finish, helper)
        first.finish()
        assert _tags(first.dir) == _tags(second.dir) == []
        assert _wire(first.dir) == "installed-contended"


class TestThreadsOfOverlappingRuns:
    """A thread started inside a run is that run's while the run is live and alone.

    While another run is live it is nobody's unless it holds the run's scope explicitly (a
    copied context, an executor item): see ``TestAnAmbiguousThreadRecordIsDiscarded``. A thread
    never given a scope, and one whose run has ended, file nothing and say so.
    """

    @pytest.mark.parametrize("order", [(0, 1), (1, 0)], ids=["a-first", "b-first"])
    def test_two_live_runs_using_plain_threads_each_file_into_their_own(
        self, tmp_path: Path, order: tuple[int, int]
    ) -> None:
        runs = [_Running(tmp_path, "A"), _Running(tmp_path, "B")]
        for index in order:
            run, tag = runs[index], ("A-thread", "B-thread")[index]

            def on_a_thread(tag: str = tag) -> None:
                held = contextvars.copy_context()  # the scope handed over explicitly
                thread = threading.Thread(target=held.run, args=(_llm, tag))
                thread.start()
                thread.join(_TIMEOUT)

            run.context.run(on_a_thread)
        for run in runs:
            run.finish()
        assert _tags(runs[0].dir) == ["A-thread"]
        assert _tags(runs[1].dir) == ["B-thread"]
        for run in runs:
            assert _unattributed(run.dir) == 0
            assert _wire(run.dir) != "scoped-truncated"

    def test_overlapping_runs_working_on_threads_at_once_never_cross(
        self, tmp_path: Path
    ) -> None:
        runs = [_Running(tmp_path, "A"), _Running(tmp_path, "B")]
        start = threading.Barrier(2)

        def work(name: str) -> None:
            start.wait(_TIMEOUT)
            for i in range(8):
                _llm(f"{name}-{i}")

        threads: list[threading.Thread] = []

        def spawn(run: _Running, name: str) -> None:
            held = contextvars.copy_context()  # the scope handed over explicitly
            thread = threading.Thread(target=held.run, args=(work, name))
            thread.start()
            threads.append(thread)

        for run, name in zip(runs, "AB"):
            run.context.run(spawn, run, name)
        for thread in threads:
            thread.join(_TIMEOUT)
        for run in runs:
            run.finish()
        assert _tags(runs[0].dir) == [f"A-{i}" for i in range(8)]
        assert _tags(runs[1].dir) == [f"B-{i}" for i in range(8)]

    def test_a_thread_of_an_overlapped_run_is_that_runs_not_the_whole_process(
        self, tmp_path: Path
    ) -> None:
        whole, token = _whole_process(tmp_path)
        run = _Running(tmp_path, "B")

        def on_a_thread() -> None:
            thread = threading.Thread(target=_llm, args=("B-thread",))
            thread.start()
            thread.join(_TIMEOUT)

        run.context.run(on_a_thread)
        run.finish()
        hooks.uninstall_all(token)
        assert _tags(run.dir) == ["B-thread"]
        assert _tags(whole.capsule_dir) == []
        assert _wire(run.dir) != "scoped-truncated"

    def test_a_thread_of_a_run_nothing_overlapped_is_still_recorded(
        self, tmp_path: Path
    ) -> None:
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)
        worker.run(lambda: _llm("A-alone"))
        b = _Running(tmp_path, "B")
        b.finish()
        a.finish()
        worker.stop()
        assert _tags(a.dir) == ["A-alone"]
        assert _wire(a.dir) == "installed-contended"

    def test_a_copied_context_and_a_pool_item_still_name_their_run(
        self, tmp_path: Path
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)

        def send() -> None:
            sender = contextvars.copy_context()
            worker.run(lambda: sender.run(_llm, "B-copied"))
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_llm, "B-pool").result(_TIMEOUT)

        b.context.run(send)
        b.finish()
        a.finish()
        worker.stop()
        assert _tags(b.dir) == ["B-copied", "B-pool"]
        assert _tags(a.dir) == []
        assert _wire(a.dir) == "installed-contended"

    def test_a_capture_opened_on_such_a_thread_records_its_own_calls(
        self, tmp_path: Path
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        opened: list[Path] = []

        def nested() -> None:
            inner = _capture(tmp_path, "inner")
            _llm("inner-1")
            opened.append(inner.cap_dir)
            inner.finish()

        worker.run(nested)
        a.finish()
        b.finish()
        worker.stop()
        assert _tags(opened[0]) == ["inner-1"]

    def test_a_call_still_open_on_such_a_thread_stays_with_its_run(
        self, tmp_path: Path
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        held = _Held()
        done = worker.submit(lambda: _llm("held", held))
        assert held.entered.wait(_TIMEOUT)
        b.finish()
        held.release.set()
        assert done.wait(_TIMEOUT)
        a.finish()
        worker.stop()
        assert _tags(a.dir) == ["held"]
        assert _tags(b.dir) == []
        assert _wire(b.dir) != "scoped-truncated"

    def test_a_pool_item_submitted_from_such_a_thread_follows_that_thread(
        self, tmp_path: Path
    ) -> None:
        """While nothing overlaps it is that run's; once another run is live it is nobody's."""
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker.run(lambda: pool.submit(_llm, "A-via-pool").result(_TIMEOUT))
            b = _Running(tmp_path, "B")
            worker.run(lambda: pool.submit(_llm, "A-via-pool-overlapped").result(_TIMEOUT))
        a.finish()
        b.finish()
        worker.stop()
        assert _tags(a.dir) == ["A-via-pool"]
        assert _tags(b.dir) == []
        assert _unattributed(a.dir) == _unattributed(b.dir) == 1

    def test_a_pool_item_whose_submitter_has_ended_files_nowhere(
        self, tmp_path: Path
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        pool = ThreadPoolExecutor(max_workers=1)
        gate = threading.Event()
        item: list[Any] = []

        def submit_then_wait() -> None:
            item.append(pool.submit(lambda: (gate.wait(_TIMEOUT), _llm("late"))))

        worker.run(submit_then_wait)
        a.finish()
        gate.set()
        item[0].result(_TIMEOUT)
        pool.shutdown()
        b.finish()
        worker.stop()
        assert _tags(a.dir) == _tags(b.dir) == []
        assert _wire(b.dir) == "scoped-truncated"

    def test_a_pool_item_whose_submitter_has_ended_goes_to_the_process_capture(
        self, tmp_path: Path
    ) -> None:
        """Its scope was only inherited, so once the run is over it names nobody."""
        whole, token = _whole_process(tmp_path)
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)
        pool = ThreadPoolExecutor(max_workers=1)
        gate = threading.Event()
        item: list[Any] = []

        def submit_then_wait() -> None:
            item.append(pool.submit(lambda: (gate.wait(_TIMEOUT), _llm("late"))))

        worker.run(submit_then_wait)
        a.finish()
        gate.set()
        item[0].result(_TIMEOUT)
        pool.shutdown()
        worker.stop()
        hooks.uninstall_all(token)
        assert _tags(a.dir) == []
        assert _tags(whole.capsule_dir) == ["late"]

    @pytest.mark.parametrize("how", ["enter_capture", "entered_scope"])
    def test_a_run_named_on_a_thread_and_then_ended_files_nowhere_not_even_to_the_process(
        self, tmp_path: Path, how: str
    ) -> None:
        """Naming a run makes the scope the thread's own: its end then means nobody's, the
        process capture's included, as for any ended scope."""
        whole, token = _whole_process(tmp_path)
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)
        scope = a.context.run(er.current_scope_snapshot)
        assert scope is not None

        def job() -> None:
            if how == "enter_capture":
                assert er.enter_capture(scope.handle)
                a.finish()
                _llm("after-end")
            else:
                with er.entered_scope(scope):
                    a.finish()
                    _llm("after-end")

        worker.run(job)
        worker.stop()
        hooks.uninstall_all(token)
        assert _tags(a.dir) == []
        assert _tags(whole.capsule_dir) == []

    @pytest.mark.parametrize("how", ["enter_capture", "entered_scope"])
    def test_naming_the_run_on_such_a_thread_files_into_it(
        self, tmp_path: Path, how: str
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = b.context.run(_Worker)
        scope = a.context.run(er.current_scope_snapshot)
        assert scope is not None

        def job() -> None:
            if how == "enter_capture":
                assert er.enter_capture(scope.handle)
                _llm("named")
            else:
                with er.entered_scope(scope):
                    _llm("named")

        worker.run(job)
        a.finish()
        b.finish()
        worker.stop()
        assert _tags(a.dir) == ["named"]
        assert _tags(b.dir) == []

    def test_a_recorder_bound_in_a_run_is_followed_by_its_threads(
        self, tmp_path: Path
    ) -> None:
        a = _Running(tmp_path, "A")
        inner = tmp_path / "inner"
        inner.mkdir()
        recorder = er.EventRecorder(inner, "i", "i")
        handle = a.context.run(er.bind_recorder, recorder)
        worker = a.context.run(_Worker)
        b = _Running(tmp_path, "B")
        seen: list[Any] = []
        worker.run(lambda: seen.append(er.get_current_recorder()))
        a.context.run(er.unbind_recorder, handle)
        b.finish()
        a.finish()
        worker.stop()
        assert seen[0] is recorder

    def test_a_stream_opened_on_such_a_thread_is_bound_to_its_run(
        self, tmp_path: Path
    ) -> None:
        from novafabric.capture.hooks import _sdk_streams

        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        bound: list[Any] = []
        worker.run(lambda: bound.append(_sdk_streams.CaptureBinding.capture().scope))
        mine = a.context.run(er.current_scope_snapshot)
        b.finish()
        a.finish()
        worker.stop()
        assert bound == [mine]

    def test_a_stream_opened_on_a_thread_of_an_ended_run_is_bound_to_no_run(
        self, tmp_path: Path
    ) -> None:
        from novafabric.capture.hooks import _sdk_streams

        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        a.finish()
        bound: list[Any] = []
        worker.run(lambda: bound.append(_sdk_streams.CaptureBinding.capture().scope))
        b.finish()
        worker.stop()
        assert bound == [None]

    def test_a_task_keeps_the_context_it_was_created_in(self, tmp_path: Path) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")

        async def call() -> None:
            async def inner() -> None:
                _llm("B-task")

            await asyncio.create_task(inner())

        b.context.run(asyncio.run, call())
        b.finish()
        a.finish()
        assert _tags(b.dir) == ["B-task"]
        assert _tags(a.dir) == []

    def test_a_thread_pools_own_threads_are_covered_too(self, tmp_path: Path) -> None:
        """An ``apply_async`` callback runs on the pool's result thread, for any submitter."""
        a = _Running(tmp_path, "A")
        pool = a.context.run(multiprocessing.pool.ThreadPool, 1)
        b = _Running(tmp_path, "B")
        done = threading.Event()

        def callback(_result: int) -> None:
            _llm("B-in-callback")
            done.set()

        try:
            b.context.run(pool.apply_async, len, ("x",), {}, callback)
            assert done.wait(_TIMEOUT)
        finally:
            pool.close()
            pool.join()
        b.finish()
        a.finish()
        assert _tags(a.dir) == _tags(b.dir) == []
        assert _wire(a.dir) == _wire(b.dir) == "scoped-truncated"

    def test_the_process_pools_manager_thread_keeps_no_scope(self) -> None:
        """It runs the done-callbacks of every submitter's futures."""
        import concurrent.futures.process as process_pool

        from novafabric.capture.hooks import _threads

        manager = object.__new__(process_pool._ExecutorManagerThread)
        assert _threads._is_pool_worker(manager)
        assert not _threads._is_pool_worker(threading.Thread(target=len))

    # ----- negative controls: what is not attributed, is dropped and said -----

    def test_a_thread_never_given_a_scope_files_nothing_while_runs_overlap(
        self, tmp_path: Path
    ) -> None:
        worker = _Worker()  # started before any run, so it holds no scope
        runs = [_Running(tmp_path, "A"), _Running(tmp_path, "B")]
        for run in runs:
            run.context.run(worker.run, lambda: _llm(_SECRET))
        for run in runs:
            run.finish()
        worker.stop()
        for run in runs:
            assert _tags(run.dir) == []
            assert _records(run.dir, "network_events.jsonl") == []
            assert _wire(run.dir) == "scoped-truncated"
            assert _unattributed(run.dir) == 2

    def test_a_native_thread_files_nothing_while_runs_overlap(self, tmp_path: Path) -> None:
        runs = [_Running(tmp_path, "A"), _Running(tmp_path, "B")]
        runs[0].context.run(_native_thread, lambda: _llm(_SECRET))
        for run in runs:
            run.finish()
        for run in runs:
            assert _tags(run.dir) == []
            assert _wire(run.dir) == "scoped-truncated"

    def test_a_thread_of_an_ended_run_files_nothing_while_other_runs_overlap(
        self, tmp_path: Path
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        a.finish()
        sealed = (a.dir / "model-calls.jsonl").read_bytes() if (
            a.dir / "model-calls.jsonl").exists() else b""
        worker.run(lambda: _llm(_SECRET))
        b.finish()
        worker.stop()
        assert _tags(a.dir) == _tags(b.dir) == []
        assert not (a.dir / "model-calls.jsonl").exists() or (
            a.dir / "model-calls.jsonl").read_bytes() == sealed
        assert _wire(b.dir) == "scoped-truncated"

    def test_late_events_of_a_finished_run_land_in_no_capsule(self, tmp_path: Path) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        held = _Held()
        worker = a.context.run(_Worker)
        done = worker.submit(lambda: _llm("late", held))
        assert held.entered.wait(_TIMEOUT)
        a.finish()
        b.context.run(_llm, "B-own")
        held.release.set()
        assert done.wait(_TIMEOUT)
        b.finish()
        worker.stop()
        assert _tags(a.dir) == []
        assert _tags(b.dir) == ["B-own"]

    # ----- a worker cannot be told whose job it is running: so nobody gets the record -----

    @pytest.mark.parametrize("starter", [0, 1], ids=["a-started", "b-started"])
    def test_a_worker_serving_another_runs_job_files_into_neither_run(
        self, tmp_path: Path, starter: int
    ) -> None:
        runs = [_Running(tmp_path, "A"), _Running(tmp_path, "B")]
        worker = runs[starter].context.run(_Worker)
        runs[1 - starter].context.run(worker.run, lambda: _llm("other-runs-job"))
        for run in runs:
            run.finish()
        worker.stop()
        for run in runs:
            assert _tags(run.dir) == []
            assert _wire(run.dir) == "scoped-truncated"
            assert _unattributed(run.dir) == 1


_DISC = "discarded_ambiguous_events"
#: A model call through the wire hooks is a record of the model-call stream and an event of the
#: recorder: both go through the same thread scope, so both are discarded and counted.
_ONE_CALL = {"model-calls.jsonl": 1, "network_events.jsonl": 1}


def _tree_holds(root: Path, needle: str) -> bool:
    """True when any file under *root* contains *needle*."""
    return any(
        needle.encode() in path.read_bytes() for path in root.rglob("*") if path.is_file()
    )


class TestAnAmbiguousThreadRecordIsDiscarded:
    """A record that comes through a thread scope that was only inherited, while another run is
    live, may belong to either run: it is written to neither, and every live run counts it
    (counts only) and reads as incomplete."""

    @staticmethod
    def _counted(run: _Running, expected: dict[str, int]) -> None:
        health = _health(run.dir)
        assert health[_DISC] == expected
        assert health["unattributed_events"] == expected
        assert health["dropped_events"] == expected
        assert _wire(run.dir) == "scoped-truncated"

    @pytest.mark.parametrize("starter", [0, 1], ids=["a-started", "b-started"])
    def test_a_worker_serving_another_runs_job_is_discarded_and_both_runs_say_so(
        self, tmp_path: Path, starter: int
    ) -> None:
        runs = [_Running(tmp_path, "A"), _Running(tmp_path, "B")]
        worker = runs[starter].context.run(_Worker)
        runs[1 - starter].context.run(worker.run, lambda: _llm(_SECRET))
        for run in runs:
            run.finish()
        worker.stop()
        for run in runs:
            assert _tags(run.dir) == []
            assert _records(run.dir, "network_events.jsonl") == []
            self._counted(run, _ONE_CALL)
        assert not _tree_holds(tmp_path, _SECRET)

    def test_a_plain_thread_of_a_run_is_discarded_too_because_it_cannot_be_told_apart(
        self, tmp_path: Path
    ) -> None:
        """The price, pinned so it is not mistaken for a bug: a thread of A that was only
        started inside A is indistinguishable from a worker that serves B."""
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        a.context.run(worker.run, lambda: _llm("A-own-work"))
        a.finish()
        b.finish()
        worker.stop()
        assert _tags(a.dir) == [] and _tags(b.dir) == []
        for run in (a, b):
            self._counted(run, _ONE_CALL)

    def test_the_same_thread_is_kept_while_nothing_overlaps(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)
        a.context.run(worker.run, lambda: _llm("A-alone"))
        b = _Running(tmp_path, "B")
        b.finish()
        a.context.run(worker.run, lambda: _llm("A-alone-again"))
        a.finish()
        worker.stop()
        assert _tags(a.dir) == ["A-alone", "A-alone-again"]
        assert _DISC not in _health(a.dir)

    def test_a_pool_item_of_an_inherited_thread_is_discarded(self, tmp_path: Path) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        pool = ThreadPoolExecutor(max_workers=1)
        b.context.run(worker.run, lambda: pool.submit(_llm, "via-pool").result(_TIMEOUT))
        a.finish()
        b.finish()
        pool.shutdown()
        worker.stop()
        assert _tags(a.dir) == [] and _tags(b.dir) == []
        for run in (a, b):
            self._counted(run, _ONE_CALL)

    def test_the_runs_own_thread_is_kept(self, tmp_path: Path) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        a.call("A-own")
        b.call("B-own")
        a.finish()
        b.finish()
        for run in (a, b):
            assert _DISC not in _health(run.dir)
        assert (_tags(a.dir), _tags(b.dir)) == (["A-own"], ["B-own"])

    def test_a_pool_item_whose_submitter_holds_its_scope_explicitly_is_kept(
        self, tmp_path: Path
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        pool = ThreadPoolExecutor(max_workers=2)
        a.context.run(lambda: pool.submit(_llm, "A-item").result(_TIMEOUT))
        b.context.run(lambda: pool.submit(_llm, "B-item").result(_TIMEOUT))
        a.finish()
        b.finish()
        pool.shutdown()
        assert (_tags(a.dir), _tags(b.dir)) == (["A-item"], ["B-item"])
        for run in (a, b):
            assert _DISC not in _health(run.dir)

    def test_the_recipe_of_handing_the_context_over_is_kept(self, tmp_path: Path) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)  # a shared worker, started inside A
        for run, tag in ((a, "A-job"), (b, "B-job")):
            sender = run.context.run(contextvars.copy_context)
            worker.run(lambda sender=sender, tag=tag: sender.run(_llm, tag))
        a.finish()
        b.finish()
        worker.stop()
        assert (_tags(a.dir), _tags(b.dir)) == (["A-job"], ["B-job"])
        for run in (a, b):
            assert _DISC not in _health(run.dir)

    def test_an_asyncio_task_is_kept(self, tmp_path: Path) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")

        async def call(tag: str) -> None:
            await asyncio.to_thread(_llm, tag)
            _llm(tag + "-direct")

        for run, tag in ((a, "A"), (b, "B")):
            run.context.run(asyncio.run, call(tag))
        a.finish()
        b.finish()
        assert sorted(_tags(a.dir)) == ["A", "A-direct"]
        assert sorted(_tags(b.dir)) == ["B", "B-direct"]
        for run in (a, b):
            assert _DISC not in _health(run.dir)

    def test_the_same_worker_is_kept_once_the_other_run_has_ended(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)
        b = _Running(tmp_path, "B")
        a.context.run(worker.run, lambda: _llm("during"))
        b.finish()
        a.context.run(worker.run, lambda: _llm("after"))
        a.finish()
        worker.stop()
        assert _tags(a.dir) == ["after"]
        assert _health(a.dir)[_DISC] == _ONE_CALL

    def test_a_capture_that_has_ended_does_not_make_the_next_one_discard(
        self, tmp_path: Path
    ) -> None:
        first = _Running(tmp_path, "first")
        first.finish()
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)
        a.context.run(worker.run, lambda: _llm("A-after"))
        a.finish()
        worker.stop()
        assert _tags(a.dir) == ["A-after"]
        assert _health(a.dir) == {}

    def test_a_thread_of_an_ended_run_is_dropped_as_before_and_not_counted_as_discarded(
        self, tmp_path: Path
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        a.finish()
        b.context.run(worker.run, lambda: _llm("late"))
        b.finish()
        worker.stop()
        assert _tags(a.dir) == [] and _tags(b.dir) == []
        assert _DISC not in _health(b.dir)

    def test_a_tool_call_a_trace_span_and_a_stream_of_the_callers_own_are_discarded(
        self, tmp_path: Path
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)

        def job() -> None:
            writer = er.get_current_writer(None)
            writer.append_tool_call({"tool_call_id": "t1", "note": _SECRET})
            writer.append_trace_span({"span_id": "s1"})
            writer.append_jsonl("vendor.jsonl", {"x": _SECRET})
            writer.write_text("notes.txt", _SECRET)
            writer.write_bytes("blob.bin", _SECRET.encode())

        b.context.run(worker.run, job)
        a.finish()
        b.finish()
        worker.stop()
        for run in (a, b):
            for name in ("tool-calls.jsonl", "vendor.jsonl"):
                assert _records(run.dir, name) == []
            # The capture's own root span is there; the discarded one is not.
            assert "s1" not in [r.get("span_id") for r in _records(run.dir, "trace.jsonl")]
            for name in ("notes.txt", "blob.bin"):
                assert not (run.dir / name).exists()
            self._counted(run, {
                "tool-calls.jsonl": 1, "trace.jsonl": 1, "vendor.jsonl": 1,
                "notes.txt": 1, "blob.bin": 1,
            })
        assert not _tree_holds(tmp_path, _SECRET)

    def test_every_record_is_counted_and_none_is_filed(self, tmp_path: Path) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        for tag in ("one", "two", "three"):
            b.context.run(worker.run, lambda tag=tag: _llm(tag))
        a.finish()
        b.finish()
        worker.stop()
        for run in (a, b):
            assert _tags(run.dir) == []
            self._counted(run, {"model-calls.jsonl": 3, "network_events.jsonl": 3})

    def test_a_record_written_straight_to_another_run_is_kept(self, tmp_path: Path) -> None:
        """The thread's inherited scope is A's; a write that names B's writer is B's own."""
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        b_writer = b.context.run(er.get_current_writer, None)
        worker.run(lambda: b_writer.append_jsonl("direct.jsonl", {"x": 1}))
        a.finish()
        b.finish()
        worker.stop()
        assert _records(b.dir, "direct.jsonl") == [{"x": 1}]
        for run in (a, b):
            assert _DISC not in _health(run.dir)

    def test_the_events_of_the_recorder_are_discarded_too(self, tmp_path: Path) -> None:
        for starter in (0, 1):
            root = tmp_path / str(starter)
            runs = [_Running(root, "A"), _Running(root, "B")]
            worker = runs[starter].context.run(_Worker)

            def job() -> None:
                recorder = er.get_current_recorder()
                assert recorder is not None
                recorder.record_network_event("GET", f"https://{_SECRET}.invalid/", "x.invalid")
                recorder.record_file_event("write", f"/tmp/{_SECRET}.txt", size_bytes=3)
                recorder.record_human_approval("a", "approved", "someone")

            runs[1 - starter].context.run(worker.run, job)
            for run in runs:
                run.finish()
            worker.stop()
            for run in runs:
                for name in ("network_events.jsonl", "file_events.jsonl"):
                    assert _records(run.dir, name) == []
                health = _health(run.dir)
                assert health[_DISC]["network_events.jsonl"] == 1
                assert health[_DISC]["file_events.jsonl"] == 1
                assert _wire(run.dir) == "scoped-truncated"
            assert not _tree_holds(root, _SECRET)

    def test_a_recorder_event_of_the_runs_own_thread_is_kept(self, tmp_path: Path) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")

        def own() -> None:
            recorder = er.get_current_recorder()
            assert recorder is not None
            recorder.record_network_event("GET", "https://example.invalid/", "example.invalid")

        a.context.run(own)
        pool = ThreadPoolExecutor(max_workers=1)
        b.context.run(lambda: pool.submit(own).result(_TIMEOUT))
        a.finish()
        b.finish()
        pool.shutdown()
        for run in (a, b):
            assert len(_records(run.dir, "network_events.jsonl")) == 1
            assert _DISC not in _health(run.dir)

    def test_a_recorder_event_of_a_lone_capture_is_kept(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)

        def job() -> None:
            recorder = er.get_current_recorder()
            assert recorder is not None
            recorder.record_network_event("GET", "https://example.invalid/", "example.invalid")

        a.context.run(worker.run, job)
        a.finish()
        worker.stop()
        assert len(_records(a.dir, "network_events.jsonl")) == 1
        assert _health(a.dir) == {}

    def test_a_recorder_event_written_to_another_captures_recorder_is_kept(
        self, tmp_path: Path
    ) -> None:
        """The thread's inherited scope is A's; an event written to B's own recorder is B's."""
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        b_recorder = b.context.run(er.get_current_recorder)
        assert b_recorder is not None
        worker.run(
            lambda: b_recorder.record_network_event("GET", "https://example.invalid/", "x.invalid")
        )
        a.finish()
        b.finish()
        worker.stop()
        assert len(_records(b.dir, "network_events.jsonl")) == 1
        for run in (a, b):
            assert _DISC not in _health(run.dir)

    def test_a_recorder_that_no_live_capture_owns_is_kept(self, tmp_path: Path) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        own = tmp_path / "unowned"
        own.mkdir()
        recorder = er.EventRecorder(capsule_dir=own, run_id="r", capsule_id="r")
        context = contextvars.Context()
        handle = context.run(er.bind_capture, recorder, None)
        worker = context.run(_Worker)
        worker.run(
            lambda: recorder.record_network_event("GET", "https://example.invalid/", "x.invalid")
        )
        context.run(er.unbind_capture, handle)
        a.finish()
        b.finish()
        worker.stop()
        assert (own / "network_events.jsonl").exists()
        for run in (a, b):
            assert _DISC not in _health(run.dir)

    def test_a_kept_record_holds_what_a_discarded_one_would_have(self, tmp_path: Path) -> None:
        """Negative control of the sentinel scans: the same content is found where it is kept."""
        a = _Running(tmp_path, "A")
        a.call(_SECRET)
        a.finish()
        assert _tree_holds(tmp_path, _SECRET)

    def test_a_discarded_record_leaves_no_content_in_a_log(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        with caplog.at_level(logging.DEBUG):
            b.context.run(worker.run, lambda: _llm(_SECRET))
        a.finish()
        b.finish()
        worker.stop()
        assert _SECRET not in caplog.text
        assert not _tree_holds(tmp_path, _SECRET)

    def test_a_failure_while_checking_discards_and_never_reaches_the_call(
        self, tmp_path: Path
    ) -> None:
        """Nothing is filed on a guess: a check that fails refuses the record."""
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)

        def job() -> None:
            _llm(_SECRET)  # must not raise
            recorder = er.get_current_recorder()
            assert recorder is not None
            recorder.record_network_event("GET", f"https://{_SECRET}.invalid/", "x.invalid")

        with patch.object(er, "scope_is_inherited", side_effect=RuntimeError("boom")):
            b.context.run(worker.run, job)
        a.finish()
        b.finish()
        worker.stop()
        assert _tags(a.dir) == [] and _tags(b.dir) == []
        assert not _tree_holds(tmp_path, _SECRET)
        assert _wire(a.dir) == "scoped-truncated"  # the capture whose scope the thread held

    def test_a_whole_process_capture_alone_is_not_another_run(self, tmp_path: Path) -> None:
        whole, token = _whole_process(tmp_path)
        run = _Running(tmp_path, "B")
        worker = run.context.run(_Worker)
        run.context.run(worker.run, lambda: _llm("B-worker"))
        run.finish()
        # Nothing was lost, so it is not marked incomplete (overlap alone is "contended").
        assert hooks.wire_capture_state(token) in {"installed", "installed-contended"}
        hooks.uninstall_all(token)
        assert _tags(run.dir) == ["B-worker"]
        assert _tags(whole.capsule_dir) == []
        assert _DISC not in _health(run.dir)

    def test_with_a_whole_process_capture_two_runs_still_discard(self, tmp_path: Path) -> None:
        whole, token = _whole_process(tmp_path)
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        b.context.run(worker.run, lambda: _llm("shared"))
        a.finish()
        b.finish()
        worker.stop()
        # The record may have been the process's own: its capture says it is incomplete.
        process_wire = hooks.wire_capture_state(token)
        process_drops = dict(_lifecycle.get(token).recorder.drop_counts)
        hooks.uninstall_all(token)
        assert _tags(a.dir) == [] and _tags(b.dir) == [] and _tags(whole.capsule_dir) == []
        for run in (a, b):
            self._counted(run, _ONE_CALL)
        assert process_wire == "scoped-truncated"
        assert process_drops == _ONE_CALL

    def test_a_discard_marks_the_whole_process_capture_too_for_a_workload_record(
        self, tmp_path: Path
    ) -> None:
        """A worker started in run A serves a job of the workload itself while B is live: the
        record is written nowhere, so the whole-process capsule must not read complete."""
        whole, token = _whole_process(tmp_path)
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        assert hooks.wire_capture_state(token) != "scoped-truncated"
        worker.run(lambda: _llm(_SECRET))
        a.finish()
        b.finish()
        worker.stop()
        process = _lifecycle.get(token)
        assert process is not None and process.gap
        assert hooks.wire_capture_state(token) == "scoped-truncated"
        assert hooks.wire_capture_state(token, final=True) == "scoped-truncated"
        counts = dict(process.recorder.drop_counts)
        hooks.uninstall_all(token)
        assert counts == _ONE_CALL
        assert _tags(a.dir) == [] and _tags(b.dir) == [] and _tags(whole.capsule_dir) == []
        assert not _tree_holds(tmp_path, _SECRET)

    def test_a_discarded_recorder_event_marks_the_whole_process_capture_too(
        self, tmp_path: Path
    ) -> None:
        whole, token = _whole_process(tmp_path)
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)

        def job() -> None:
            recorder = er.get_current_recorder()
            assert recorder is not None
            recorder.record_file_event("write", "/tmp/x.txt", size_bytes=1)

        worker.run(job)
        a.finish()
        b.finish()
        worker.stop()
        process = _lifecycle.get(token)
        assert process is not None and process.gap
        assert hooks.wire_capture_state(token, final=True) == "scoped-truncated"
        assert process.recorder.drop_counts == {"file_events.jsonl": 1}
        hooks.uninstall_all(token)
        assert _records(whole.capsule_dir, "file_events.jsonl") == []


class TestWhatADiscardMarks:
    """The marks a discard leaves, one path at a time."""

    @staticmethod
    def _registered(*, process_wide: bool = False) -> Any:
        capture = _lifecycle.LiveCapture(
            f"t-{uuid.uuid4().hex}", None, "s", layer_span_id="", process_wide=process_wide
        )
        assert _lifecycle.register(capture, limit=16)
        return capture

    def test_a_capture_with_no_recorder_still_reads_incomplete(self) -> None:
        owner, other = self._registered(), self._registered()
        try:
            assert _lifecycle._note_ambiguous(owner, "model-calls.jsonl") is True
            assert owner.gap and other.gap
        finally:
            _lifecycle.remove(owner.token)
            _lifecycle.remove(other.token)

    def test_a_whole_process_capture_is_marked_when_a_run_record_is_discarded(self) -> None:
        run, other, whole = self._registered(), self._registered(), self._registered(
            process_wide=True
        )
        try:
            assert _lifecycle._note_ambiguous(run, "model-calls.jsonl") is True
            assert run.gap and other.gap and whole.gap
        finally:
            for capture in (run, other, whole):
                _lifecycle.remove(capture.token)

    def test_a_whole_process_capture_as_owner_is_never_refused(self) -> None:
        whole, run = self._registered(process_wide=True), self._registered()
        try:
            assert _lifecycle._note_ambiguous(whole, "model-calls.jsonl") is False
            assert not whole.gap and not run.gap
        finally:
            _lifecycle.remove(whole.token)
            _lifecycle.remove(run.token)

    def test_a_check_that_fails_on_a_writer_record_marks_the_capsule(
        self, tmp_path: Path
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)
        with patch.object(er, "scope_is_inherited", side_effect=RuntimeError("boom")):
            b.context.run(
                worker.run, lambda: er.get_current_writer(None).append_jsonl("v.jsonl", {"x": 1})
            )
        a.finish()
        b.finish()
        worker.stop()
        assert _records(a.dir, "v.jsonl") == [] and _records(b.dir, "v.jsonl") == []
        assert _wire(a.dir) == "scoped-truncated"

    def test_a_check_that_fails_on_a_recorder_event_counts_a_drop(self, tmp_path: Path) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        worker = a.context.run(_Worker)

        def job() -> None:
            recorder = er.get_current_recorder()
            assert recorder is not None
            recorder.record_file_event("write", "/tmp/x.txt", size_bytes=1)

        with patch.object(er, "scope_is_inherited", side_effect=RuntimeError("boom")):
            b.context.run(worker.run, job)
        a.finish()
        b.finish()
        worker.stop()
        assert _records(a.dir, "file_events.jsonl") == []
        assert _health(a.dir)["dropped_events"] == {"file_events.jsonl": 1}
        assert _wire(a.dir) == "scoped-truncated"


class TestTheProductsOwnThreadsAreNotDiscarded:
    """NovaFabric starts threads inside a run (``watch_thread`` closes a stream's capsule from
    one). Their finalisation writes go through the capsule writer, not the run's scope, so a
    second live run never makes the product discard its own records."""

    def test_a_capsule_closed_from_a_thread_started_inside_the_run_is_complete(
        self, tmp_path: Path
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")

        def close_from_a_thread() -> None:
            thread = threading.Thread(target=a.cap.finish)  # inherits A's scope
            thread.start()
            thread.join(_TIMEOUT)

        a.context.run(close_from_a_thread)
        b.finish()
        assert (a.dir / "env.lock").exists()
        assert (a.dir / "replay.yaml").exists()
        spans = _records(a.dir, "trace.jsonl")
        assert any(str(r.get("name", "")).endswith(".A") for r in spans)
        assert _DISC not in _health(a.dir)
        assert _wire(a.dir) != "scoped-truncated"


class TestIncompleteIsSaid:
    def test_the_sender_finishing_first_does_not_file_into_the_receiver(
        self, tmp_path: Path
    ) -> None:
        worker = _Worker()
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        gate = threading.Event()
        worker.submit(lambda: gate.wait(_TIMEOUT))
        pending = a.context.run(worker.submit, lambda: _llm("A-queued"))
        a.finish()
        gate.set()
        assert pending.wait(_TIMEOUT)
        b.finish()
        worker.stop()
        assert _tags(b.dir) == []
        assert _wire(b.dir) == "scoped-truncated"

    def test_the_legacy_uninstall_marks_the_owner_it_cuts_off(self, tmp_path: Path) -> None:
        a = _Running(tmp_path, "A")
        hooks.uninstall_all()
        a.call("A-after")
        a.finish()
        assert _tags(a.dir) == []
        assert _wire(a.dir) == "scoped-truncated"

    def test_a_failed_write_counted_by_the_callers_recorder_marks_the_run(
        self, tmp_path: Path
    ) -> None:
        own = tmp_path / "own"
        own.mkdir()
        recorder = er.EventRecorder(own, "x", "x")
        er.set_current_recorder(recorder)
        try:
            a = _Running(tmp_path, "A")
            with patch.object(CapsuleWriter, "append_model_call", side_effect=OSError("disk")):
                a.call("A1")
            a.finish()
        finally:
            er.clear_current_recorder(recorder)
        assert _wire(a.dir) == "scoped-truncated"

    def test_a_decorated_run_says_that_another_capture_overlapped_it(
        self, tmp_path: Path
    ) -> None:
        import yaml

        from novafabric.sdk.agent import agent

        @agent(name="r", version="1", capsule_dir=tmp_path / "ag")
        def run() -> None:
            _Running(tmp_path, "other").finish()

        run()
        directory, = (tmp_path / "ag").iterdir()
        manifest = yaml.safe_load((directory / "capsule.yaml").read_text())
        assert manifest["metadata"]["wire_capture"] == "installed-contended"

    def test_a_decorated_run_says_when_a_call_was_still_open(self, tmp_path: Path) -> None:
        import yaml

        from novafabric.sdk.agent import agent

        held = _Held()

        @agent(name="r", version="1", capsule_dir=tmp_path / "ag")
        def run() -> threading.Thread:
            thread = threading.Thread(target=_llm, args=("open", held))
            thread.start()
            assert held.entered.wait(_TIMEOUT)
            return thread

        thread = run()
        held.release.set()
        thread.join(_TIMEOUT)
        directory, = (tmp_path / "ag").iterdir()
        manifest = yaml.safe_load((directory / "capsule.yaml").read_text())
        assert manifest["metadata"]["wire_capture"] == "scoped-truncated"

    def test_an_earlier_loss_on_the_callers_recorder_does_not_mark_a_later_run(
        self, tmp_path: Path
    ) -> None:
        own = tmp_path / "own"
        own.mkdir()
        recorder = er.EventRecorder(own, "x", "x")
        recorder.note_drop("model-calls.jsonl")
        er.set_current_recorder(recorder)
        try:
            a = _Running(tmp_path, "A")
            a.call("A1")
            a.finish()
        finally:
            er.clear_current_recorder(recorder)
        assert _wire(a.dir) == "installed"

    def test_a_finished_runs_thread_never_reaches_somebody_elses_recorder(
        self, tmp_path: Path
    ) -> None:
        a = _Running(tmp_path, "A")
        worker = a.context.run(_Worker)
        a.finish()
        own = tmp_path / "own"
        own.mkdir()
        recorder = er.EventRecorder(own, "x", "x")
        er.set_current_recorder(recorder)
        seen: list[Any] = []
        try:
            worker.run(lambda: seen.append(er.get_current_recorder()))
        finally:
            er.clear_current_recorder(recorder)
            worker.stop()
        assert seen[0] is not recorder


def _tool_hook(seam: str) -> Any:
    """The capture sink of one framework seam, built as the shared layer builds it."""
    from novafabric.adapters._adk_tool_seam import AdkToolHook
    from novafabric.adapters._langchain_tool_seam import LangChainToolHook
    from novafabric.adapters._oai_tool_seam import OaiToolHook

    cls = {"adk": AdkToolHook, "openai-agents": OaiToolHook, "langchain": LangChainToolHook}[seam]
    return cls(hooks._lifecycle.LayerWriter(), "0" * 16)  # type: ignore[arg-type]


def _tool_call() -> Any:
    from novafabric.adapters._adk_tool_seam import AdkToolCall

    return AdkToolCall(
        tool_name="lookup", arguments={}, not_canonical=None, function_call_id="c1",
        mutation_class="read", tool_class="t.Tool", qualname="t.lookup", long_running=False,
        tool_context=SimpleNamespace(),
    )


@pytest.mark.parametrize("seam", ["adk", "openai-agents", "langchain"])
class TestFrameworkToolsInFlight:
    def test_a_tool_still_running_when_its_run_closes_is_counted(
        self, tmp_path: Path, seam: str
    ) -> None:
        run = _Running(tmp_path, "A")
        hook, call = _tool_hook(seam), _tool_call()
        run.context.run(hook.before, call)
        run.finish()
        run.context.run(hook.after, call.tool_context, "done")
        assert _records(run.dir, "tool-calls.jsonl") == []
        assert _wire(run.dir) == "scoped-truncated"
        assert _unattributed(run.dir, "tool-calls.jsonl") == 1

    def test_a_finished_tool_leaves_no_mark(self, tmp_path: Path, seam: str) -> None:
        run = _Running(tmp_path, "A")
        hook, call = _tool_hook(seam), _tool_call()
        run.context.run(hook.before, call)
        run.context.run(hook.after, call.tool_context, "done")
        run.finish()
        assert len(_records(run.dir, "tool-calls.jsonl")) == 1
        assert _wire(run.dir) == "installed"

    def test_another_calls_end_does_not_end_this_one(self, tmp_path: Path, seam: str) -> None:
        run = _Running(tmp_path, "A")
        hook, call = _tool_hook(seam), _tool_call()
        run.context.run(hook.before, call)
        run.context.run(hook.after, SimpleNamespace(), "not this call's")
        run.finish()
        assert _wire(run.dir) == "scoped-truncated"

    def test_a_tool_record_that_cannot_be_written_is_not_left_open(
        self, tmp_path: Path, seam: str
    ) -> None:
        run = _Running(tmp_path, "A")
        hook, call = _tool_hook(seam), _tool_call()
        run.context.run(hook.before, call)
        with patch.object(CapsuleWriter, "append_tool_call", side_effect=OSError("disk")):
            run.context.run(hook.after, call.tool_context, "done")
        capture = hooks._lifecycle.get(run.cap.hook_token)
        assert capture is not None and capture.pending == {}
        run.finish()
        assert _wire(run.dir) == "scoped-truncated"


# --------------------------------------------------------------------------- #
# a call that is closed, not finished (a collected coroutine or task)
# --------------------------------------------------------------------------- #


class _Never:
    def __await__(self) -> Any:
        yield


async def _never(*_args: Any, **_kwargs: Any) -> Any:
    await _Never()


def _httpx_call(writer: Any) -> Any:
    from novafabric.capture.hooks._httpx import HttpxHook

    request = httpx.Request("POST", _URL, json={"model": "m", "messages": [
        {"role": "user", "content": _SECRET}]})
    return HttpxHook(writer, "p")._wrapped_send_async(request, original=_never)


def _aiohttp_call(writer: Any) -> Any:
    from novafabric.capture.hooks._aiohttp import AiohttpHook

    return AiohttpHook(writer, "p")._wrapped_request(
        "POST", _URL, original=_never, json={"prompt": _SECRET})


def _openai_call(writer: Any) -> Any:
    from novafabric.capture.hooks._openai import OpenAIHook

    return OpenAIHook(writer, "p")._intercept_async(
        "chat", _never, "", {"model": "m", "messages": [{"role": "user", "content": _SECRET}]})


def _anthropic_call(writer: Any) -> Any:
    from novafabric.capture.hooks._anthropic import AnthropicHook

    return AnthropicHook(writer, "p")._intercept_async(
        _never, {"model": "m", "messages": [{"role": "user", "content": _SECRET}]})


def _tool_function_call(_writer: Any) -> Any:
    @record.tool
    async def act(value: str) -> None:
        await _never()

    return act(_SECRET)


_ASYNC_CALLS = [
    (_httpx_call, "model-calls.jsonl"),
    (_aiohttp_call, "model-calls.jsonl"),
    (_openai_call, "model-calls.jsonl"),
    (_anthropic_call, "model-calls.jsonl"),
    (_tool_function_call, "tool-calls.jsonl"),
]


def _whole_capsule(capsule_dir: Path) -> bytes:
    return b"".join(p.read_bytes() for p in capsule_dir.rglob("*") if p.is_file())


# "Closing this waits for no lock held elsewhere" is checked by a bound on the wall clock.
# Each wait for a lock has its own bound (``WAIT_S``, ``CLOSE_WAIT_S``, the install wait), so
# a close that did wait would still return, and look prompt to any wider bound: the tests that
# check it raise those bounds, hold their lock for longer than theirs, and can then allow a
# loaded machine its time.
_PROMPT = 30.0
_HELD = 60.0


@pytest.fixture
def _locks_that_never_give_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_locks, "WAIT_S", 2 * _HELD)
    monkeypatch.setattr(_lifecycle, "CLOSE_WAIT_S", 2 * _HELD)
    monkeypatch.setattr(hooks, "_INSTALL_WAIT_S", 2 * _HELD)


def _close(coroutine: Any) -> None:
    # A ContextVar reset refuses a context it was not set in; the collector ignores that.
    with contextlib.suppress(ValueError):
        coroutine.close()


class TestAbandonedCalls:
    @pytest.mark.parametrize(
        ("start", "stream"), _ASYNC_CALLS, ids=[c.__name__.strip("_") for c, _ in _ASYNC_CALLS])
    def test_closed_in_another_runs_context_it_is_filed_nowhere(
        self, tmp_path: Path, start: Any, stream: str
    ) -> None:
        a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
        coroutine = a.context.run(lambda: start(hooks._lifecycle.LayerWriter()))
        a.context.run(coroutine.send, None)
        b.context.run(_close, coroutine)
        b.finish()
        a.finish()
        assert _records(b.dir, stream) == []
        assert _SECRET.encode() not in _whole_capsule(b.dir)
        assert _records(a.dir, stream) == []
        assert _wire(a.dir) == "scoped-truncated"
        assert _unattributed(a.dir, stream) == 1  # counted as a call with no record
        assert _wire(b.dir) == "scoped-concurrent"

    @pytest.mark.usefixtures("_locks_that_never_give_up")
    @pytest.mark.parametrize(
        ("start", "stream"), _ASYNC_CALLS, ids=[c.__name__.strip("_") for c, _ in _ASYNC_CALLS])
    def test_closing_it_waits_for_no_capture_lock(
        self, tmp_path: Path, start: Any, stream: str
    ) -> None:
        a = _Running(tmp_path, "A")
        coroutine = a.context.run(lambda: start(hooks._lifecycle.LayerWriter()))
        a.context.run(coroutine.send, None)
        capture = hooks._lifecycle.get(a.cap.hook_token)
        assert capture is not None
        held, go, done = threading.Event(), threading.Event(), threading.Event()

        def writer() -> None:
            with capture.lock:
                held.set()
                go.wait(_HELD)

        def collector() -> None:
            with hooks._lifecycle.LOCK:
                a.context.run(_close, coroutine)
                done.set()

        threading.Thread(target=writer, daemon=True).start()
        assert held.wait(_TIMEOUT)
        threading.Thread(target=collector, daemon=True).start()
        returned = done.wait(_PROMPT)
        go.set()
        assert done.wait(_TIMEOUT)
        a.finish()
        assert returned, "closing an abandoned call waited for the capture's lock"
        assert _wire(a.dir) == "scoped-truncated"

    @pytest.mark.usefixtures("_locks_that_never_give_up")
    def test_a_call_made_by_its_cleanup_takes_no_lock_either(self, tmp_path: Path) -> None:
        """The collector may be borrowing a thread that holds a capture's lock."""
        made: list[str] = []

        @hooks._lifecycle.tracked("tool-calls.jsonl")
        def cleanup() -> None:
            made.append("made")

        @hooks._lifecycle.tracked("model-calls.jsonl")
        async def call() -> None:
            try:
                await _never()
            finally:
                cleanup()

        a = _Running(tmp_path, "A")
        coroutine = a.context.run(call)
        a.context.run(coroutine.send, None)
        held, go, done = threading.Event(), threading.Event(), threading.Event()

        def holder() -> None:
            with hooks._lifecycle.LOCK:
                held.set()
                go.wait(_HELD)

        def collector() -> None:
            a.context.run(_close, coroutine)
            done.set()

        threading.Thread(target=holder, daemon=True).start()
        assert held.wait(_TIMEOUT)
        threading.Thread(target=collector, daemon=True).start()
        returned = done.wait(_PROMPT)
        go.set()
        assert done.wait(_TIMEOUT)
        a.finish()
        assert returned, "cleanup of an abandoned call waited for the registry lock"
        assert made == ["made"]
        assert _wire(a.dir) == "scoped-truncated"

    def test_an_error_thrown_into_it_reaches_the_call_it_wraps(self, tmp_path: Path) -> None:
        """How asyncio cancels a task that is not waiting on a future."""
        from novafabric.capture.hooks._httpx import HttpxHook

        seen: list[BaseException] = []

        async def original(*_args: Any, **_kwargs: Any) -> Any:
            try:
                await _never()
            except BaseException as exc:
                seen.append(exc)
                raise

        a = _Running(tmp_path, "A")
        request = httpx.Request("POST", _URL, **_chat_kwargs())
        coroutine = a.context.run(
            lambda: HttpxHook(hooks._lifecycle.LayerWriter(), "p")
            ._wrapped_send_async(request, original=original))
        a.context.run(coroutine.send, None)
        thrown = OSError("down")
        with pytest.raises(OSError):
            a.context.run(coroutine.throw, thrown)
        assert seen == [thrown]
        a.finish()
        assert len(_records(a.dir)) == 1
        assert _wire(a.dir) == "installed"

    @pytest.mark.parametrize("outcome", ["returns", "raises", "is cancelled"])
    def test_a_call_that_ends_any_other_way_is_recorded_and_leaves_no_mark(
        self, tmp_path: Path, outcome: str
    ) -> None:
        from novafabric.capture.hooks._httpx import HttpxHook

        a = _Running(tmp_path, "A")

        async def original(*_args: Any, **_kwargs: Any) -> Any:
            await asyncio.sleep(_TIMEOUT if outcome == "is cancelled" else 0)
            if outcome == "raises":
                raise OSError("down")
            return _response()

        async def body() -> Any:
            request = httpx.Request("POST", _URL, **_chat_kwargs())
            call = asyncio.ensure_future(HttpxHook(er.get_current_writer(), "p")
                                         ._wrapped_send_async(request, original=original))
            await asyncio.sleep(0.01)
            if outcome == "is cancelled":
                call.cancel()
            try:
                return (await call).status_code
            except (OSError, asyncio.CancelledError) as exc:
                return type(exc).__name__

        result = a.context.run(asyncio.run, body())
        a.finish()
        assert result == {"returns": 200, "raises": "OSError",
                          "is cancelled": "CancelledError"}[outcome]
        assert len(_records(a.dir)) == 1
        assert _wire(a.dir) == "installed"


def _adapter_run(root: Path) -> Any:
    from novafabric.adapters._entry_points import wrap_entry_points

    agent = SimpleNamespace(run=_never)
    wrap_entry_points(
        agent, ["run"], framework="t", run_name="n", data_dir=root,
        in_flight=contextvars.ContextVar("in_flight", default=False))
    return agent.run()


def _agent_run(root: Path) -> Any:
    from novafabric.sdk.agent import agent

    @agent(name="n", version="1", capsule_dir=root)
    async def run() -> None:
        await _never()

    return run()


def _graph_run(root: Path) -> Any:
    from novafabric.adapters.langgraph import _WrappedGraph

    return _WrappedGraph(SimpleNamespace(ainvoke=_never), "n", root, {}).ainvoke({})


class TestAbandonedRuns:
    """A whole run whose coroutine is closed somewhere else still gives its capture back."""

    @pytest.mark.usefixtures("_locks_that_never_give_up")
    @pytest.mark.parametrize(
        "start", [_adapter_run, _agent_run, _graph_run], ids=["adapter", "agent", "graph"])
    @pytest.mark.parametrize("inside_a_lock", [False, True], ids=["plain", "inside-a-lock"])
    def test_its_capture_is_released_and_the_other_run_is_untouched(
        self, tmp_path: Path, start: Any, inside_a_lock: bool
    ) -> None:
        context = contextvars.Context()
        root = tmp_path / "abandoned"
        coroutine = context.run(start, root)
        context.run(coroutine.send, None)
        (abandoned,) = list(hooks._lifecycle._captures.values())
        b = _Running(tmp_path / "other", "B")
        held, go, done = threading.Event(), threading.Event(), threading.Event()

        def writer() -> None:
            with abandoned.lock:
                held.set()
                go.wait(_HELD)

        def collector() -> None:
            with hooks._lifecycle.LOCK if inside_a_lock else contextlib.nullcontext():
                b.context.run(_close, coroutine)
                done.set()

        if inside_a_lock:
            threading.Thread(target=writer, daemon=True).start()
            assert held.wait(_TIMEOUT)
        threading.Thread(target=collector, daemon=True).start()
        returned = done.wait(_PROMPT)
        go.set()
        assert done.wait(_TIMEOUT)
        _join_deferred_releases()
        assert returned, "closing an abandoned run waited for a capture lock"
        assert list(hooks._lifecycle._captures) == [b.cap.hook_token]
        assert list(root.rglob("capsule.yaml")), "the abandoned run wrote no capsule"
        b.call("B-own")
        b.finish()
        assert _tags(b.dir) == ["B-own"]


def test_no_adapter_coroutine_can_skip_its_finish_on_a_context_reset() -> None:
    import novafabric.adapters

    offenders = []
    for path in sorted(Path(novafabric.adapters.__file__).parent.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.AsyncFunctionDef):
                continue
            guarded = {
                id(inner)
                for block in ast.walk(node)
                if isinstance(block, ast.Try) and any(
                    isinstance(h.type, ast.Name) and h.type.id == "ValueError"
                    for h in block.handlers)
                for statement in block.body
                for inner in ast.walk(statement)
            }
            calls = [c for c in ast.walk(node)
                     if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)]
            if any(c.func.attr == "finish" for c in calls):  # type: ignore[attr-defined]
                offenders += [
                    f"{path.name}:{c.lineno}" for c in calls
                    if c.func.attr == "reset" and id(c) not in guarded  # type: ignore[attr-defined]
                ]
    assert offenders == []


# --------------------------------------------------------------------------- #
# the lock-order rule: what a finaliser can reach never waits for a capture lock
# --------------------------------------------------------------------------- #


def _async_with_run(root: Path) -> Any:
    """An abandoned ``async with`` over a framework run (pydantic-ai, llamaindex)."""
    from novafabric.adapters._capsule import begin_capture
    from novafabric.adapters._streaming import GuardedAsyncContext

    class _Context:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc: Any) -> bool:
            return False

    async def run() -> None:
        async with GuardedAsyncContext(
            _Context(),
            begin=lambda: begin_capture(framework="t", run_name="n", data_dir=root),
            in_flight=contextvars.ContextVar("in_flight", default=False),
            settle=lambda _value: None,
        ):
            await _never()

    return run()


def _openai_trace_run(root: Path) -> Any:
    """``with trace(...)`` of the OpenAI Agents SDK around an abandoned run."""
    from novafabric.adapters.openai_agents import NovaCapsuleTracingProcessor

    processor = NovaCapsuleTracingProcessor(root)
    trace = SimpleNamespace(trace_id="t", name="n")

    async def run() -> None:
        processor.on_trace_start(trace)
        try:
            await _never()
        finally:
            processor.on_trace_end(trace)

    return run()


def _join_deferred_releases() -> None:
    assert _locks.drain_deferred(_TIMEOUT)


@pytest.mark.usefixtures("_locks_that_never_give_up")
@pytest.mark.parametrize(
    "start", [_async_with_run, _adapter_run, _agent_run, _graph_run, _openai_trace_run],
    ids=["async-with", "adapter", "agent", "graph", "openai-trace"])
def test_a_run_collected_inside_the_registry_while_another_starts_does_not_deadlock(
    tmp_path: Path, start: Any
) -> None:
    """Starting a run holds the layer lock and waits for the registry: never the reverse."""
    context = contextvars.Context()
    coroutine = context.run(start, tmp_path)
    context.run(coroutine.send, None)
    assert len(hooks._lifecycle._captures) == 1
    held, go, done = threading.Event(), threading.Event(), threading.Event()

    def starting_another_run() -> None:
        with hooks._LAYER_LOCK:
            held.set()
            go.wait(_HELD)

    def collector() -> None:
        with hooks._lifecycle.LOCK:
            context.run(_close, coroutine)
            done.set()

    threading.Thread(target=starting_another_run, daemon=True).start()
    assert held.wait(_TIMEOUT)
    threading.Thread(target=collector, daemon=True).start()
    returned = done.wait(_PROMPT)
    go.set()
    assert done.wait(_TIMEOUT)
    _join_deferred_releases()
    assert returned, "closing an abandoned run waited for the layer lock"
    assert not hooks._lifecycle._captures
    assert list(tmp_path.rglob("capsule.yaml"))


def _closed_inside_the_registry(close: Any, library: threading.Lock) -> bool:
    """Run *close* inside a capture lock while *library* is held elsewhere: did it return?"""
    done = threading.Event()

    def collector() -> None:
        with hooks._lifecycle.LOCK:
            close()
            done.set()

    with library:
        threading.Thread(target=collector, daemon=True).start()
        returned = done.wait(_PROMPT)
    assert done.wait(_TIMEOUT)
    _join_deferred_releases()
    return returned


@pytest.mark.usefixtures("_locks_that_never_give_up")
@pytest.mark.parametrize(
    "start", [_async_with_run, _adapter_run, _agent_run, _graph_run, _openai_trace_run],
    ids=["async-with", "adapter", "agent", "graph", "openai-trace"])
def test_a_release_inside_a_capture_lock_takes_no_library_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
) -> None:
    """A capsule is sealed by code whose locks have no bound, so none of it runs there."""
    from novafabric.capture.secrets import SecretScannerV0

    context = contextvars.Context()
    coroutine = context.run(start, tmp_path)
    context.run(coroutine.send, None)
    library, held = threading.Lock(), []
    scan = SecretScannerV0.scan_and_redact

    def scanning(self: Any) -> Any:
        held.append(_locks.holding())
        with library:
            return scan(self)

    monkeypatch.setattr(SecretScannerV0, "scan_and_redact", scanning)
    assert _closed_inside_the_registry(lambda: context.run(_close, coroutine), library)
    assert held and not any(held), "the capsule was sealed inside a capture lock"
    assert list(tmp_path.rglob("capsule.yaml"))


@pytest.mark.usefixtures("_locks_that_never_give_up")
def test_a_run_closed_inside_a_capture_lock_runs_none_of_the_applications_code(
    tmp_path: Path,
) -> None:
    """smolagents reads the agent's memory when a run ends, and the agent is the user's."""
    from novafabric.adapters import smolagents
    from novafabric.adapters._capsule import begin_capture
    from novafabric.adapters._streaming import Closer

    library, held = threading.Lock(), []

    class _Agent:
        @property
        def memory(self) -> None:
            held.append(_locks.holding())
            with library:
                return None

    cap = contextvars.Context().run(
        begin_capture, framework="t", run_name="n", data_dir=tmp_path)
    closer = Closer(smolagents._Handle(cap, _Agent(), smolagents._RunState(), []))
    assert _closed_inside_the_registry(lambda: closer.close(partial="dropped"), library)
    assert held == [False]
    assert list(tmp_path.rglob("capsule.yaml"))


def _langchain_tool_call(hook: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.adapters import _langchain_tool_seam as seam

    current = SimpleNamespace(mutation_class="read")
    call = dataclasses.replace(_tool_call(), arguments={"q": _SECRET}, tool_context=current)
    monkeypatch.setattr(seam, "describe_call", lambda *_a, **_k: call)
    return seam._aask(hook, current, _never)  # type: ignore[arg-type]


@pytest.fixture
def _oai_handler_restored() -> Iterator[None]:
    """Give the Agents seam back the handler it had before the test.

    ``monkeypatch`` cannot do this here: it restores the value it saw when it patched, and a
    run started before that patch had installed its own hook, which the run's release has
    removed by the time the patch is undone. Restoring that value left a dead hook installed
    for every later test in the process.
    """
    from novafabric.adapters import _oai_tool_seam as seam

    before = seam._get_handler()
    yield
    seam._set_handler(before)


def _openai_wrapped_tool_call(hook: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.adapters import _oai_tool_seam as seam

    context = SimpleNamespace()
    call = dataclasses.replace(_tool_call(), arguments={"q": _SECRET}, tool_context=context)
    monkeypatch.setattr(seam, "describe_call", lambda *_a, **_k: call)
    seam._set_handler(hook)  # put back by _oai_handler_restored, not by monkeypatch
    monkeypatch.setattr(seam, "_skip", lambda _func: False)
    invoker = object.__new__(seam._SeamInvoker)
    invoker._inner, invoker._func, invoker._tool = _never, None, SimpleNamespace(name="t")
    invoker._config = SimpleNamespace(mutation_class_for=lambda _name: "read")
    return invoker(context, "{}")


def _openai_observed_tool_call(hook: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.adapters import _oai_tool_seam as seam

    context = SimpleNamespace()
    call = dataclasses.replace(_tool_call(), arguments={"q": _SECRET}, tool_context=context)
    monkeypatch.setattr(seam, "describe_call", lambda *_a, **_k: call)
    seam._set_handler(hook)  # put back by _oai_handler_restored, not by monkeypatch
    monkeypatch.setattr(seam, "_observer_skip", lambda _tool: False)
    monkeypatch.setattr(seam, "_wrapped_callable", lambda _tool: None)
    return seam._observing(_never)(function_tool=SimpleNamespace(), context=context)


@pytest.mark.parametrize(
    ("start", "seam"),
    [(_langchain_tool_call, "langchain"), (_openai_wrapped_tool_call, "openai-agents"),
     (_openai_observed_tool_call, "openai-agents")],
    ids=["langchain", "openai-wrapped", "openai-observed"])
@pytest.mark.usefixtures("_oai_handler_restored")
def test_a_framework_tool_call_closed_in_another_runs_context_is_filed_nowhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any, seam: str
) -> None:
    a, b = _Running(tmp_path, "A"), _Running(tmp_path, "B")
    hook = _tool_hook(seam)
    coroutine = a.context.run(start, hook, monkeypatch)
    a.context.run(coroutine.send, None)
    b.context.run(_close, coroutine)
    b.finish()
    a.finish()
    assert _records(b.dir, "tool-calls.jsonl") == []
    assert _SECRET.encode() not in _whole_capsule(b.dir)
    assert _records(a.dir, "tool-calls.jsonl") == []
    assert _wire(a.dir) == "scoped-truncated"
    assert _wire(b.dir) == "scoped-concurrent"


@pytest.mark.usefixtures("_locks_that_never_give_up")
@pytest.mark.parametrize(
    ("start", "seam"),
    [(_langchain_tool_call, "langchain"), (_openai_wrapped_tool_call, "openai-agents"),
     (_openai_observed_tool_call, "openai-agents")],
    ids=["langchain", "openai-wrapped", "openai-observed"])
@pytest.mark.usefixtures("_oai_handler_restored")
def test_closing_a_framework_tool_call_waits_for_no_capture_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any, seam: str
) -> None:
    """The collector can be running in the call's own context, inside a capture lock."""
    a = _Running(tmp_path, "A")
    coroutine = a.context.run(start, _tool_hook(seam), monkeypatch)
    a.context.run(coroutine.send, None)
    capture = hooks._lifecycle.get(a.cap.hook_token)
    assert capture is not None
    held, go, done = threading.Event(), threading.Event(), threading.Event()

    def writer() -> None:
        with capture.lock:
            held.set()
            go.wait(_HELD)

    def collector() -> None:
        with hooks._lifecycle.LOCK:
            a.context.run(_close, coroutine)
            done.set()

    threading.Thread(target=writer, daemon=True).start()
    assert held.wait(_TIMEOUT)
    threading.Thread(target=collector, daemon=True).start()
    returned = done.wait(_PROMPT)
    go.set()
    assert done.wait(_TIMEOUT)
    a.finish()
    assert returned, "closing an abandoned tool call waited for the capture's lock"
    assert _wire(a.dir) == "scoped-truncated"


#: A release that no finaliser reaches: the error path of an awaited A2A interceptor,
#: before the call it captures exists.
_RELEASES_OUTSIDE_A_FINALISER = {("a2a.py", "_before")}


def test_every_function_that_releases_a_capture_is_safe_to_reach_from_a_finaliser() -> None:
    root = Path(novafabric.__file__).parent
    offenders = []
    for path in sorted([*(root / "adapters").glob("*.py"), *(root / "sdk").glob("*.py")]):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            releases = any(
                isinstance(inner, ast.Name) and inner.id == "uninstall_all"
                for inner in ast.walk(node))
            marked = any(ast.unparse(d) == "finaliser_safe" for d in node.decorator_list)
            if releases and not marked and (path.name, node.name) not in (
                    _RELEASES_OUTSIDE_A_FINALISER):
                offenders.append(f"{path.name}:{node.name}")
    assert offenders == []


def test_shared_locks_a_finaliser_reaches_are_reentrant() -> None:
    from novafabric.adapters.smolagents import _RunState
    from novafabric.capture.hooks import _fail_open, _sdk_streams

    for lock in (_fail_open._warned_lock, _sdk_streams._late_drops_lock, _RunState().lock):
        with lock:
            assert lock.acquire(blocking=False), "a finaliser here would deadlock its thread"
            lock.release()


def _cleaning_up(*_args: Any, **_kwargs: Any) -> Any:
    """A run body that makes a call of its own on the way out."""

    async def body() -> None:
        try:
            await _never()
        finally:
            _llm("A-cleanup")

    return body()


def _entry_point_body(root: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.adapters._entry_points import wrap_entry_points

    async def run() -> None:
        await _cleaning_up()

    target = SimpleNamespace(run=run)
    wrap_entry_points(
        target, ["run"], framework="t", run_name="n", data_dir=root,
        in_flight=contextvars.ContextVar("in_flight", default=False))
    return target.run()


def _agent_body(root: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.sdk.agent import agent

    @agent(name="n", version="1", capsule_dir=root)
    async def run() -> None:
        await _cleaning_up()

    return run()


def _graph_body(root: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.adapters.langgraph import _WrappedGraph

    return _WrappedGraph(SimpleNamespace(ainvoke=_cleaning_up), "n", root, {}).ainvoke({})


def _ray_body(root: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.adapters.ray_core import capture_task

    @capture_task("n", data_dir=root)
    async def run() -> None:
        await _cleaning_up()

    return run()


def _haystack_body(root: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.adapters import haystack

    monkeypatch.setattr(haystack, "require", lambda *_names: None)
    pipeline = SimpleNamespace(run_async=_cleaning_up)
    return haystack.wrap_pipeline(pipeline, data_dir=root).run_async()


def _pydantic_ai_body(root: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.adapters import pydantic_ai

    monkeypatch.setattr(pydantic_ai, "require", lambda *_names: None)
    return pydantic_ai.wrap_agent(SimpleNamespace(run=_cleaning_up), data_dir=root).run()


def _llamaindex_body(root: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.adapters import llamaindex

    monkeypatch.setattr(llamaindex, "require", lambda *_names: None)

    async def aquery() -> None:
        await _cleaning_up()

    engine = SimpleNamespace(query=lambda: None, aquery=aquery)
    return llamaindex.wrap_engine(engine, data_dir=root).aquery()


def _llamaindex_handed_back_body(root: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.adapters import llamaindex

    monkeypatch.setattr(llamaindex, "require", lambda *_names: None)
    engine = SimpleNamespace(query=_cleaning_up)
    return llamaindex.wrap_engine(engine, data_dir=root).query()


_BODIES = [
    _entry_point_body, _agent_body, _graph_body, _ray_body, _haystack_body,
    _pydantic_ai_body, _llamaindex_body, _llamaindex_handed_back_body,
]


class TestCleanupOfADroppedRun:
    """The collector closes a dropped run wherever it happens to be running."""

    @pytest.mark.parametrize("start", _BODIES, ids=lambda f: f.__name__.strip("_"))
    def test_its_own_calls_on_the_way_out_go_to_nobody(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
    ) -> None:
        context = contextvars.Context()
        coroutine = context.run(start, tmp_path / "a", monkeypatch)
        context.run(coroutine.send, None)
        b = _Running(tmp_path / "b", "B")
        b.context.run(coroutine.close)  # as the collector does, inside B
        b.call("B-own")
        b.finish()
        (a,) = _capsules(tmp_path / "a")
        assert _tags(b.dir) == ["B-own"]
        assert _wire(b.dir) != "scoped-truncated"
        assert _tags(a) == []
        assert _wire(a) == "scoped-truncated"

    @pytest.mark.parametrize("start", _BODIES, ids=lambda f: f.__name__.strip("_"))
    def test_a_cancelled_run_still_records_them(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: Any
    ) -> None:
        context = contextvars.Context()
        coroutine = context.run(start, tmp_path / "a", monkeypatch)
        context.run(coroutine.send, None)
        with pytest.raises(asyncio.CancelledError):
            context.run(coroutine.throw, asyncio.CancelledError())
        (a,) = _capsules(tmp_path / "a")
        assert _tags(a) == ["A-cleanup"]
        manifest = yaml.safe_load((a / "capsule.yaml").read_text())
        assert manifest.get("metadata", {}).get("wire_capture") != "scoped-truncated"


# --------------------------------------------------------------------------- #
# the stream name in a diagnostic comes from the fixed set
class _CallerString(str):
    pass


@pytest.mark.parametrize(
    ("given", "named"),
    [("trace.jsonl", "trace.jsonl"), (f"{_SECRET}.jsonl", "other")],
)
def test_a_dropped_record_is_named_from_the_fixed_set_not_by_the_caller_s_string(
    given: str, named: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[str] = []
    scoped = SimpleNamespace(
        live=True, process_wide=False, gap=False,
        recorder=SimpleNamespace(note_unattributed=seen.append),
    )
    caplog.set_level(logging.DEBUG, logger=_lifecycle._log.name)

    with monkeypatch.context() as patched:  # undone before the module's own teardown
        patched.setattr(_lifecycle, "_captures", {"a": scoped})
        assert _lifecycle.place(_CallerString(given)) is None

    [dropped] = [
        r for r in caplog.records
        if getattr(r, "nova_event", "") == "capture.unscoped_record_dropped"
    ]
    assert seen == [named] and dropped.__dict__["stream"] == named
    assert type(seen[0]) is str and type(dropped.__dict__["stream"]) is str
