"""The opt-in pre-execution hold on ``record.tool`` (experimental).

The body runs only on a ``True`` decision, or -- unless fail-closed was asked
for -- when the decider itself timed out or failed. Either way the record says
which of those happened.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import functools
import inspect
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from novafabric.capture import _hold, _tool_scope, record
from novafabric.capture import _tool_codec as codec
from novafabric.capture._tool_content_projection import STRUCTURAL_EXTENSIONS
from novafabric.capture.hooks._python_tool import PythonToolHook
from novafabric.replay._contract import ReplayEventLog
from novafabric.replay._dispatcher import _PythonToolServer
from novafabric.replay._errors import ReplayToolRecordNotServableError
from novafabric.sdk.agent import agent

_SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "src/novafabric/schemas/tool-call.schema.json")
    .read_text()
)


class _ListWriter:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def append_tool_call(self, rec: dict[str, Any]) -> None:
        self.records.append(rec)


@contextlib.contextmanager
def _capturing() -> Iterator[list[dict[str, Any]]]:
    writer = _ListWriter()
    hook = PythonToolHook(writer, "0123456789abcdef")  # type: ignore[arg-type]
    hook.install()
    try:
        yield writer.records
    finally:
        hook.uninstall()


def _tool(decider: Any, ran: list[int], **options: Any) -> Any:
    @record.tool(hold=decider, **options)
    def send(amount: int) -> dict[str, int]:
        ran.append(amount)
        return {"sent": amount}

    return send


def _not_servable_reason(rec: dict[str, Any]) -> str:
    assert rec["extensions"][codec.RESULT_CODEC_EXT] == codec.CODEC_NOT_SERVABLE
    return str(rec["extensions"][codec.NOT_SERVABLE_REASON_EXT])


def _raises(_request: _hold.HoldRequest) -> bool:
    raise RuntimeError("approval service is down: token=abc")


def _evidence(rec: dict[str, Any]) -> tuple[Any, ...]:
    jsonschema.validate(rec, _SCHEMA)
    ext = rec["extensions"]
    return ext[_hold.HOLD_EXT], ext[_hold.HOLD_EXECUTED_EXT], ext[_hold.HOLD_FAIL_MODE_EXT]


def test_approved_call_runs_and_the_decider_saw_the_call() -> None:
    seen: list[_hold.HoldRequest] = []
    ran: list[int] = []
    send = _tool(lambda request: seen.append(request) or True, ran)
    with _capturing() as records:
        assert send(5) == {"sent": 5}
    assert ran == [5]
    assert (seen[0].tool_name, seen[0].args, seen[0].kwargs) == ("send", (5,), {})
    assert _evidence(records[0]) == ("approved", True, "proceed")
    assert records[0]["status"] == "success"


@pytest.mark.parametrize("fail_closed", [False, True])
def test_denied_call_never_runs_in_either_fail_mode(fail_closed: bool) -> None:
    ran: list[int] = []
    send = _tool(lambda _r: False, ran, hold_fail_closed=fail_closed)
    with _capturing() as records, pytest.raises(record.ToolDeniedError) as caught:
        send(5)
    assert ran == [] and caught.value.outcome == "denied"
    assert records[0]["status"] == "denied"
    assert records[0]["extensions"][_hold.HOLD_EXECUTED_EXT] is False
    assert records[0]["extensions"][codec.RESULT_CODEC_EXT] == codec.CODEC_NOT_SERVABLE
    jsonschema.validate(records[0], _SCHEMA)


@pytest.mark.parametrize(
    ("decider", "outcome", "error_type"),
    [(_raises, "error", "RuntimeError"), (lambda _r: None, "error", "TypeError")],
)
def test_broken_decider_proceeds_by_default_and_says_so(
    decider: Any, outcome: str, error_type: str
) -> None:
    ran: list[int] = []
    with _capturing() as records:
        _tool(decider, ran)(5)
    assert ran == [5]
    assert _evidence(records[0]) == (outcome, True, "proceed")
    assert records[0]["extensions"][_hold.HOLD_ERROR_TYPE_EXT] == error_type
    assert "token=abc" not in json.dumps(records[0])


def test_broken_decider_blocks_when_fail_closed() -> None:
    ran: list[int] = []
    send = _tool(_raises, ran, hold_fail_closed=True)
    with _capturing() as records, pytest.raises(record.ToolDeniedError):
        send(5)
    assert ran == []
    assert _evidence(records[0]) == ("error", False, "deny")


@pytest.mark.parametrize("fail_closed", [False, True])
def test_timeout_is_recorded_and_follows_the_fail_mode(fail_closed: bool) -> None:
    release = threading.Event()
    ran: list[int] = []
    send = _tool(
        lambda _r: release.wait(30), ran, hold_timeout_s=0.05, hold_fail_closed=fail_closed
    )
    with _capturing() as records:
        if fail_closed:
            with pytest.raises(record.ToolDeniedError):
                send(5)
        else:
            send(5)
    release.set()
    assert ran == ([] if fail_closed else [5])
    assert _evidence(records[0])[:2] == ("timeout", not fail_closed)


def _set_amount(request: _hold.HoldRequest, amount: int) -> None:
    request.args[0]["amount"] = amount
    request.kwargs["lines"].append(amount)


def test_a_decider_cannot_change_what_runs_or_what_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    ran: list[Any] = []

    def decide(request: _hold.HoldRequest) -> bool:
        _set_amount(request, 999)
        return True

    @record.tool(hold=decide)
    def pay(order: dict[str, int], *, lines: list[int]) -> None:
        ran.append((dict(order), list(lines)))

    @record.tool(hold=decide)
    async def pay_async(order: dict[str, int], *, lines: list[int]) -> None:
        ran.append((dict(order), list(lines)))

    order, lines = {"amount": 5}, [1]
    with _capturing() as records:
        pay(order, lines=lines)
        asyncio.run(pay_async(order, lines=lines))
    assert ran == [({"amount": 5}, [1])] * 2
    assert (order, lines) == ({"amount": 5}, [1])
    assert [r["arguments"] for r in records] == [{"order": {"amount": 5}, "lines": [1]}] * 2


def test_a_late_decider_cannot_change_the_arguments_of_a_running_tool() -> None:
    started, changed = threading.Event(), threading.Event()
    ran: list[Any] = []

    def decide(request: _hold.HoldRequest) -> bool:
        started.wait(30)
        _set_amount(request, 777)
        changed.set()
        return False

    @record.tool(hold=decide, hold_timeout_s=0.05)
    def pay(order: dict[str, int], *, lines: list[int]) -> None:
        started.set()
        assert changed.wait(30)
        ran.append((order, lines))

    pay({"amount": 5}, lines=[1])
    assert ran == [({"amount": 5}, [1])]


@pytest.mark.parametrize("fail_closed", [False, True])
def test_arguments_that_cannot_be_copied_are_an_error_and_ask_nothing(fail_closed: bool) -> None:
    asked: list[Any] = []
    ran: list[int] = []

    @record.tool(
        ignore=("lock",),
        hold=lambda request: asked.append(request) or True,
        hold_fail_closed=fail_closed,
    )
    def send(lock: Any) -> None:
        ran.append(1)

    with _capturing() as records:
        if fail_closed:
            with pytest.raises(record.ToolDeniedError) as caught:
                send(threading.Lock())
            assert caught.value.outcome == "error"
        else:
            send(threading.Lock())
    assert asked == []
    assert ran == ([] if fail_closed else [1])
    assert _evidence(records[0])[:2] == ("error", not fail_closed)
    assert records[0]["extensions"][_hold.HOLD_ERROR_TYPE_EXT] == "TypeError"


def test_body_error_after_approval_is_an_executed_error() -> None:
    @record.tool(hold=lambda _r: True)
    def boom() -> None:
        raise ValueError("x")

    with _capturing() as records, pytest.raises(ValueError):
        boom()
    assert records[0]["status"] == "error"
    assert _evidence(records[0]) == ("approved", True, "proceed")


def test_async_tool_is_held_too() -> None:
    ran: list[int] = []

    @record.tool(hold=lambda request: request.args[0] < 10)
    async def send(amount: int) -> int:
        ran.append(amount)
        return amount

    async def main() -> None:
        assert await send(5) == 5
        with pytest.raises(record.ToolDeniedError):
            await send(50)

    with _capturing() as records:
        asyncio.run(main())
    assert ran == [5]
    assert [r["status"] for r in records] == ["success", "denied"]


def test_hold_applies_outside_capture() -> None:
    ran: list[int] = []
    with pytest.raises(record.ToolDeniedError):
        _tool(lambda _r: False, ran)(5)
    assert ran == []


def test_a_call_that_does_not_bind_is_still_put_to_the_decider() -> None:
    asked: list[Any] = []
    with pytest.raises(TypeError):
        _tool(lambda r: asked.append(r) or True, [])(1, 2)
    assert len(asked) == 1


def _with_session(fn: Any) -> Any:
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def inner_async(*args: Any, **kwargs: Any) -> Any:
            return await fn("session", *args, **kwargs)

        return inner_async

    @functools.wraps(fn)
    def inner(*args: Any, **kwargs: Any) -> Any:
        return fn("session", *args, **kwargs)

    return inner


@pytest.mark.parametrize("is_async", [False, True])
def test_a_decorator_that_completes_the_arguments_does_not_skip_the_hold(
    is_async: bool,
) -> None:
    ran: list[str] = []

    def drop(session: str, table: str) -> None:
        ran.append(table)

    async def drop_async(session: str, table: str) -> None:
        ran.append(table)

    held = record.tool(hold=lambda _r: False, hold_fail_closed=True)(
        _with_session(drop_async if is_async else drop)
    )
    with pytest.raises(record.ToolDeniedError):
        asyncio.run(held("users")) if is_async else held("users")
    assert ran == []


@pytest.mark.parametrize("approved", [False, True])
@pytest.mark.parametrize("is_async", [False, True])
def test_a_call_that_a_decorator_completes_is_recorded(is_async: bool, approved: bool) -> None:
    """Only the decorator's own arguments bind the signature; the body still runs or is denied."""
    ran: list[str] = []

    def drop(session: str, table: str) -> str:
        ran.append(table)
        return table

    async def drop_async(session: str, table: str) -> str:
        return drop(session, table)

    held = record.tool(hold=lambda _r: approved, hold_fail_closed=True)(
        _with_session(drop_async if is_async else drop)
    )
    with _capturing() as records, contextlib.suppress(record.ToolDeniedError):
        asyncio.run(held("users")) if is_async else held("users")

    assert ran == (["users"] if approved else [])
    [rec] = records
    assert _evidence(rec)[:2] == (("approved", True) if approved else ("denied", False))
    assert rec["status"] == ("success" if approved else "denied")
    # What the tool was really given is not known, so replay must not serve this record.
    assert rec["extensions"][codec.RESULT_CODEC_EXT] == codec.CODEC_NOT_SERVABLE
    assert "could not be matched" in rec["extensions"][codec.NOT_SERVABLE_REASON_EXT]


@pytest.mark.parametrize("kind", ["function", "async", "method", "partial"])
def test_a_call_that_the_function_itself_refuses_is_not_recorded(kind: str) -> None:
    """Nothing wraps the function, so Python refuses the call before any of its code runs."""
    ran: list[int] = []

    def send_sync(amount: int) -> None:
        ran.append(amount)

    async def send_async(amount: int) -> None:
        ran.append(amount)

    class Sender:
        def send(self, amount: int) -> None:
            ran.append(amount)

    body: Any = {
        "function": send_sync, "async": send_async, "method": Sender().send,
        "partial": functools.partial(send_sync),
    }[kind]
    send = record.tool(name="send", hold=lambda _r: True)(body)
    with _capturing() as records, pytest.raises(TypeError):
        asyncio.run(send(1, 2)) if kind == "async" else send(1, 2)

    assert ran == []
    assert records == []


def test_a_denied_call_that_does_not_fit_an_unwrapped_function_leaves_no_record() -> None:
    send = _tool(lambda _r: False, [])
    with _capturing() as records, pytest.raises(record.ToolDeniedError):
        send(1, 2)

    assert records == []


def test_a_refused_call_through_a_decorator_is_recorded_as_unknown() -> None:
    @record.tool
    @_with_session
    def pay(session: str, amount: int) -> None: ...

    with _capturing() as records, pytest.raises(TypeError):
        pay()  # type: ignore[call-arg]

    [rec] = records
    assert rec["status"] == "error"
    assert "unknown whether the function body ran" in _not_servable_reason(rec)


def test_a_completed_call_whose_body_raises_type_error_is_recorded() -> None:
    ran: list[str] = []

    @record.tool
    @_with_session
    def pay(session: str, amount: str) -> int:
        ran.append(amount)
        return amount + 1  # type: ignore[operator, no-any-return]

    with _capturing() as records, pytest.raises(TypeError):
        pay("5")  # type: ignore[call-arg]

    assert ran == ["5"]
    [rec] = records
    assert rec["status"] == "error" and rec["error"]["type"] == "TypeError"
    assert "unknown whether the function body ran" in _not_servable_reason(rec)


def _plain(fn: Any) -> Any:
    """A wrapper that is not ``async``: the tool looks like a plain function."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return fn(*args, **kwargs)

    return wrapper


@pytest.mark.parametrize("fails", [False, True])
def test_a_returned_coroutine_is_recorded_when_it_has_been_awaited(fails: bool) -> None:
    inner: dict[str, Any] = {}

    @record.tool
    @_plain
    async def send(amount: int) -> int:
        await asyncio.sleep(0)
        _tool_scope.mark_nested(inner)
        if fails:
            raise ValueError("no")
        return amount

    with _capturing() as records:
        coroutine = send(5)
        assert records == []  # nothing has run yet
        if fails:
            with pytest.raises(ValueError):
                asyncio.run(coroutine)
        else:
            assert asyncio.run(coroutine) == 5

    [rec] = records
    jsonschema.validate(rec, _SCHEMA)
    assert rec["status"] == ("error" if fails else "success")
    assert "awaiting what the function returned" in _not_servable_reason(rec)
    assert inner["extensions"][_tool_scope.WITHIN_TOOL_CALL_EXT] == rec["tool_call_id"]


@pytest.mark.parametrize("fails", [False, True])
def test_a_returned_task_is_recorded_when_it_has_finished(fails: bool) -> None:
    async def body() -> int:
        if fails:
            raise ValueError("no")
        return 7

    @record.tool
    def send() -> Any:
        return asyncio.ensure_future(body())

    async def scenario() -> None:
        task = send()
        assert isinstance(task, asyncio.Task)  # the workload keeps what it was given
        with contextlib.suppress(ValueError):
            await task
        await asyncio.sleep(0)

    with _capturing() as records:
        asyncio.run(scenario())

    [rec] = records
    assert rec["status"] == ("error" if fails else "success")
    assert "awaiting what the function returned" in _not_servable_reason(rec)


def test_a_returned_task_that_is_cancelled_still_leaves_a_record() -> None:
    ran: list[bool] = []

    @record.tool
    def start() -> Any:
        ran.append(True)
        return asyncio.ensure_future(asyncio.sleep(60))

    async def scenario() -> None:
        task = start()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)

    with _capturing() as records:
        asyncio.run(scenario())

    assert ran == [True]
    [rec] = records
    jsonschema.validate(rec, _SCHEMA)
    assert rec["status"] == "error"
    assert "was cancelled" in _not_servable_reason(rec)


@pytest.mark.parametrize("outcome", ["success", "error", "cancelled"])
def test_a_returned_thread_future_is_recorded_when_it_has_finished(outcome: str) -> None:
    release, recorded = threading.Event(), threading.Event()

    def body() -> int:
        release.wait(10)
        if outcome == "error":
            raise ValueError("no")
        return 7

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool, _capturing() as records:
        if outcome == "cancelled":
            pool.submit(release.wait, 10)  # the one worker is busy: the next job can be cancelled

        @record.tool
        def send() -> Any:
            return pool.submit(body)

        future = send()
        assert isinstance(future, concurrent.futures.Future)
        assert records == []  # it has not ended
        future.add_done_callback(lambda _future: recorded.set())  # runs after the record's
        if outcome == "cancelled":
            assert future.cancel()
        release.set()
        assert recorded.wait(10)

    [rec] = records
    jsonschema.validate(rec, _SCHEMA)
    assert rec["status"] == ("success" if outcome == "success" else "error")
    reason = _not_servable_reason(rec)
    assert ("was cancelled" if outcome == "cancelled" else "a future the function returned") in reason


@pytest.mark.parametrize("runs", [1, 2])
def test_a_thread_future_returned_inside_an_agent_keeps_its_record(
    tmp_path: Path, runs: int
) -> None:
    # A concurrent future runs its done-callback in the worker thread, outside the
    # capture's context; with two captures open there is no one writer to fall back on.
    open_together = threading.Barrier(runs, timeout=10)

    @record.tool
    def send(release: threading.Event) -> Any:
        return pool.submit(release.wait, 10)

    @agent(name="a", version="1", capsule_dir=tmp_path)
    def run() -> None:
        open_together.wait()
        release = threading.Event()
        future = send(release)  # still running: the record is written from the worker
        release.set()
        assert future.result(timeout=10)
        open_together.wait()  # neither capture ends while the other is still calling

    with concurrent.futures.ThreadPoolExecutor(max_workers=runs) as pool:
        with concurrent.futures.ThreadPoolExecutor(max_workers=runs) as workloads:
            for done in [workloads.submit(run) for _ in range(runs)]:
                done.result(timeout=30)

    capsules = sorted(tmp_path.glob("*/tool-calls.jsonl"))
    assert len(capsules) == runs
    for stream in capsules:
        [line] = stream.read_text(encoding="utf-8").splitlines()
        assert json.loads(line)["status"] == "success"


@pytest.mark.parametrize("approved", [True, False])
def test_a_partial_that_carries_a_wrapped_signature_keeps_its_record(approved: bool) -> None:
    ran: list[int] = []

    def pay(account: str, amount: int) -> int:
        ran.append(amount)
        return amount

    # Its own signature says it takes two arguments; the partial supplies the first.
    filled = functools.update_wrapper(functools.partial(pay, "s"), pay)
    tool = record.tool(hold=lambda _request: approved)(filled)

    with _capturing() as records:
        if approved:
            assert tool(5) == 5
        else:
            with pytest.raises(record.ToolDeniedError):
                tool(5)

    assert ran == ([5] if approved else [])
    assert len(records) == 1


def test_another_awaitable_is_handed_back_untouched_and_not_called_known() -> None:
    class Deferred:
        def __await__(self) -> Any:
            yield

    made = Deferred()

    @record.tool
    def send() -> Any:
        return made

    with _capturing() as records:
        assert send() is made

    [rec] = records
    assert "how the call ended is unknown" in _not_servable_reason(rec)


def test_a_decider_with_an_async_call_method_is_refused() -> None:
    class Decider:
        async def __call__(self, request: Any) -> bool:
            return False

    with pytest.raises(TypeError):
        record.tool(hold=Decider())(lambda: None)


def test_without_a_hold_the_record_carries_no_hold_evidence() -> None:
    @record.tool
    def plain() -> int:
        return 1

    with _capturing() as records:
        plain()
    assert not [k for k in records[0]["extensions"] if k.startswith(_hold.HOLD_EXT)]


def test_hold_evidence_survives_content_minimisation() -> None:
    assert {
        _hold.HOLD_EXT, _hold.HOLD_EXECUTED_EXT, _hold.HOLD_FAIL_MODE_EXT,
        _hold.HOLD_WAITED_MS_EXT, _hold.HOLD_ERROR_TYPE_EXT,
    } <= STRUCTURAL_EXTENSIONS


@pytest.mark.parametrize(
    ("options", "error"),
    [
        ({"hold_fail_closed": True}, ValueError),
        ({"hold_timeout_s": 5}, ValueError),
        ({"hold": lambda _r: True, "hold_timeout_s": 0}, ValueError),
        ({"hold": lambda _r: True, "hold_timeout_s": float("inf")}, ValueError),
        ({"hold": True}, TypeError),
    ],
)
def test_bad_hold_options_are_rejected_at_decoration(
    options: dict[str, Any], error: type[Exception]
) -> None:
    with pytest.raises(error):
        record.tool(**options)(lambda: None)


def test_coroutine_decider_is_rejected() -> None:
    async def decide(_request: _hold.HoldRequest) -> bool:
        return True

    with pytest.raises(TypeError):
        record.tool(hold=decide)(lambda: None)


@pytest.mark.parametrize(("decision", "served"), [(True, True), (False, False)])
def test_mocked_replay_asks_nothing_and_never_runs_the_body(
    decision: bool, served: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    asked: list[Any] = []
    ran: list[int] = []
    send = _tool(lambda request: asked.append(request) or decision, ran)
    with _capturing() as records, contextlib.suppress(record.ToolDeniedError):
        send(5)
    asked.clear()
    ran.clear()
    server = _PythonToolServer(
        records,
        divergence_policy="fail",
        events=ReplayEventLog(tmp_path / "events.jsonl"),
        permitted=frozenset({"none"}),
    )
    previous = record._set_tool_handler(server)
    try:
        if served:
            assert send(5) == {"sent": 5}
        else:
            with pytest.raises(ReplayToolRecordNotServableError, match="held and not run"):
                send(5)
    finally:
        record._set_tool_handler(previous)
    assert asked == [] and ran == []


@pytest.mark.parametrize("stop", [KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_an_interrupted_body_still_leaves_a_record(stop: type[BaseException]) -> None:
    ran: list[bool] = []

    @record.tool
    def send() -> None:
        ran.append(True)
        raise stop

    with _capturing() as records, pytest.raises(stop):
        send()

    assert ran == [True]
    [rec] = records
    jsonschema.validate(rec, _SCHEMA)
    assert rec["status"] == "error"
    assert rec["error"]["type"] == stop.__name__
    assert "cancelled or interrupted" in _not_servable_reason(rec)


def test_a_cancelled_async_call_still_leaves_a_record() -> None:
    @record.tool
    async def send() -> None:
        await asyncio.sleep(60)

    async def scenario() -> None:
        task = asyncio.ensure_future(send())
        await asyncio.sleep(0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    with _capturing() as records:
        asyncio.run(scenario())

    [rec] = records
    assert "cancelled or interrupted" in _not_servable_reason(rec)


@pytest.mark.parametrize("stop", [KeyboardInterrupt, SystemExit])
def test_an_interrupted_returned_coroutine_still_leaves_a_record(
    stop: type[BaseException],
) -> None:
    @record.tool
    @_plain
    async def send() -> None:
        raise stop

    with _capturing() as records:
        coroutine = send()
        with pytest.raises(stop):
            asyncio.run(coroutine)

    [rec] = records
    jsonschema.validate(rec, _SCHEMA)
    assert rec["error"]["type"] == stop.__name__
    assert "cancelled or interrupted" in _not_servable_reason(rec)


def test_a_call_cancelled_while_held_leaves_no_record() -> None:
    release = threading.Event()
    ran: list[int] = []

    def slow(_request: _hold.HoldRequest) -> bool:
        release.wait(10)
        return True

    @record.tool(hold=slow)
    async def send(amount: int) -> None:
        ran.append(amount)

    async def scenario() -> None:
        task = asyncio.ensure_future(send(1))
        await asyncio.sleep(0.05)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    with _capturing() as records:
        try:
            asyncio.run(scenario())
        finally:
            release.set()

    assert ran == [] and records == []


def test_the_record_holds_the_arguments_the_call_was_made_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def tool(items: list[int]) -> int:
        items.append(99)
        return len(items)

    # The first capture is at the default level, whatever the shell exports.
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    wrapped = record.tool(tool)
    with _capturing() as records:
        wrapped([1, 2])
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    with _capturing() as forensic:
        wrapped([1, 2])

    [digested], [kept] = records, forensic
    assert kept["arguments"] == {"items": [1, 2]}
    expected = codec.redacted_arguments_digest({"items": [1, 2]})
    assert digested["extensions"][codec.ARGUMENTS_DIGEST_EXT] == expected
