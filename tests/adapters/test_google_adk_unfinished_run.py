"""An ADK run that did not finish never reads ``success``.

Three ways it did. ADK swallows a cancellation raised inside a model or a tool and ends
the run as usual, so a run is a success only when its answer is observed. A caller that stops reading ``run_async`` (``break``, an exception in
the loop body, ``aclose()``) gets ``after_run_callback`` from ADK as for a finished
run. A run cancelled by ``asyncio.timeout`` in the caller's own task may get no run
callback at all, so it stayed open, with the wire hooks claimed, until the task ended;
that end alone never says the run completed.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml

pytest.importorskip("google.adk.runners")

from google.adk.agents import (  # noqa: E402
    BaseAgent,
    LlmAgent,
    LoopAgent,
    ParallelAgent,
    SequentialAgent,
)
from google.adk.agents.live_request_queue import LiveRequestQueue  # noqa: E402
from google.adk.agents.run_config import RunConfig  # noqa: E402
from google.adk.code_executors.base_code_executor import BaseCodeExecutor  # noqa: E402
from google.adk.code_executors.code_execution_utils import CodeExecutionResult  # noqa: E402
from google.adk.events import Event, EventActions  # noqa: E402
from google.adk.models import BaseLlm, LlmResponse  # noqa: E402
from google.adk.models.base_llm_connection import BaseLlmConnection  # noqa: E402
from google.adk.plugins.base_plugin import BasePlugin  # noqa: E402
from google.adk.runners import Runner  # noqa: E402
from google.adk.sessions import InMemorySessionService  # noqa: E402
from google.adk.tools import FunctionTool, LongRunningFunctionTool  # noqa: E402
from google.genai import types  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from novafabric.adapters.google_adk import make_plugin  # noqa: E402


def _content(*parts: types.Part) -> types.Content:
    return types.Content(role="model", parts=list(parts))


def _text(text: str) -> types.Content:
    return _content(types.Part(text=text))


class _Says(BaseAgent):
    async def _run_async_impl(self, ctx: Any) -> AsyncGenerator[Any, None]:
        yield Event(author=self.name, invocation_id=ctx.invocation_id, content=_text("hi"))


class _Raises(BaseAgent):
    async def _run_async_impl(self, ctx: Any) -> AsyncGenerator[Any, None]:
        raise ValueError("boom")
        yield  # pragma: no cover


class _Hangs(BaseAgent):
    async def _run_async_impl(self, ctx: Any) -> AsyncGenerator[Any, None]:
        await asyncio.sleep(60)
        yield  # pragma: no cover


class _Refused(BaseAgent):
    """Yields what a refused model call yields: an error event, and no exception."""

    async def _run_async_impl(self, ctx: Any) -> AsyncGenerator[Any, None]:
        yield Event(
            author=self.name, invocation_id=ctx.invocation_id,
            error_code="SAFETY", error_message="refused",
        )


class _GivesUpOnAChild(BaseAgent):
    """Stops its sub-agent with a timeout of its own and carries on."""

    async def _run_async_impl(self, ctx: Any) -> AsyncGenerator[Any, None]:
        try:
            async with asyncio.timeout(0.05):
                async for event in self.sub_agents[0].run_async(ctx):
                    yield event  # pragma: no cover
        except TimeoutError:
            pass
        yield Event(author=self.name, invocation_id=ctx.invocation_id, content=_text("done"))


class _SlowModel(BaseLlm):
    async def generate_content_async(
        self, llm_request: Any, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        await asyncio.sleep(60)
        yield LlmResponse(content=_text("late"))  # pragma: no cover


class _AnsweringModel(BaseLlm):
    async def generate_content_async(
        self, llm_request: Any, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        yield LlmResponse(content=_text("answer"))


class _ToolCallingModel(BaseLlm):
    tool: str = "lookup"

    async def generate_content_async(
        self, llm_request: Any, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        yield LlmResponse(content=_content(
            types.Part(function_call=types.FunctionCall(name=self.tool, args={}))
        ))


def lookup() -> str:
    """Look something up."""
    return "found"  # pragma: no cover


class _Cancel:
    """Cancels the run from the point inside it that the test means to interrupt."""

    def __init__(self) -> None:
        self.now: Any = None

    async def hang(self) -> None:
        self.now()
        await asyncio.sleep(60)


class _HangingModel(BaseLlm):
    cancel: Any

    async def generate_content_async(
        self, llm_request: Any, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        await self.cancel.hang()
        yield LlmResponse(content=_text("late"))  # pragma: no cover


class _TransferringModel(BaseLlm):
    async def generate_content_async(
        self, llm_request: Any, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        yield LlmResponse(content=_content(types.Part(
            function_call=types.FunctionCall(name="transfer_to_agent", args={"agent_name": "c"})
        )))


def _transfer_to_a_slow_model(cancel: _Cancel) -> LlmAgent:
    child = LlmAgent(name="c", model=_HangingModel(model="fake", cancel=cancel))
    return LlmAgent(name="r", model=_TransferringModel(model="fake"), sub_agents=[child])


def _transfer_to_a_slow_tool(cancel: _Cancel) -> LlmAgent:
    async def wait() -> str:
        """Wait."""
        await cancel.hang()
        return "done"  # pragma: no cover

    child = LlmAgent(
        name="c",
        model=_ToolCallingModel(model="fake", tool="wait"),
        tools=[FunctionTool(wait)],
    )
    return LlmAgent(name="r", model=_TransferringModel(model="fake"), sub_agents=[child])


def _slow_before_agent(cancel: _Cancel) -> LlmAgent:
    async def before(callback_context: Any) -> None:
        await cancel.hang()

    return LlmAgent(
        name="one", model=_AnsweringModel(model="fake"), before_agent_callback=before
    )


class _SlowAfterRun(BasePlugin):
    def __init__(self, cancel: _Cancel) -> None:
        super().__init__(name="slow_after_run")
        self.cancel = cancel

    async def after_run_callback(self, *, invocation_context: Any) -> None:
        await self.cancel.hang()


class _TakesEvents(BasePlugin):
    """Answers ``on_event_callback``, so ADK asks no plugin registered after it."""

    def __init__(self) -> None:
        super().__init__(name="takes_events")

    async def on_event_callback(self, *, invocation_context: Any, event: Any) -> Any:
        return event


def _drive(
    tmp_path: Path, agent: BaseAgent, consume: Any, first: tuple[BasePlugin, ...] = (),
    last: tuple[BasePlugin, ...] = (),
) -> tuple[dict[str, Any], list[str]]:
    """Run *consume*(events) in one task; returns the capsule and the released hooks."""
    released: list[str] = []

    async def _main() -> None:
        sessions = InMemorySessionService()
        session = await sessions.create_session(app_name="app", user_id="u")
        runner = Runner(
            agent=agent, app_name="app", session_service=sessions,
            plugins=[*first, make_plugin(data_dir=tmp_path), *last],
        )

        def _events(**kwargs: Any) -> Any:
            return runner.run_async(
                user_id="u", session_id=session.id,
                new_message=types.Content(role="user", parts=[types.Part(text="hi")]),
                **kwargs,
            )

        _events.live = lambda **kwargs: runner.run_live(  # type: ignore[attr-defined]
            user_id="u", session_id=session.id,
            run_config=RunConfig(response_modalities=["AUDIO"]), **kwargs,
        )
        # the synchronous ``Runner.run``, for a test that drives it from a thread
        _events.sync = lambda: runner.run(  # type: ignore[attr-defined]
            user_id="u", session_id=session.id,
            new_message=types.Content(role="user", parts=[types.Part(text="hi")]),
        )
        await consume(_events)
        await asyncio.sleep(0.2)  # ADK's generator is closed by the loop's finalizer

    with (
        patch("novafabric.adapters.google_adk.capture_environment", MagicMock(return_value={})),
        patch("novafabric.capture.hooks.install_all", return_value="own:test"),
        patch("novafabric.capture.hooks.uninstall_all", side_effect=released.append),
    ):
        asyncio.run(_main())

    (path,) = tmp_path.glob("*/capsule.yaml")
    manifest: dict[str, Any] = yaml.safe_load(path.read_text())
    return manifest, released


async def _read_all(events: Any) -> None:
    async for _ in events():
        pass


async def _break(events: Any) -> None:
    async for _ in events():
        break


async def _raise_in_body(events: Any) -> None:
    with pytest.raises(KeyError):
        async for _ in events():
            raise KeyError("caller")


async def _aclose(events: Any) -> None:
    async with aclosing(events()) as stream:
        await anext(stream)


def _sequence(second: type[BaseAgent]) -> SequentialAgent:
    return SequentialAgent(name="seq", sub_agents=[_Says(name="a1"), second(name="a2")])


@pytest.mark.parametrize("stop", [_break, _raise_in_body, _aclose])
@pytest.mark.parametrize("second", [_Raises, _Says], ids=["next_would_fail", "next_unrun"])
def test_stopping_before_the_next_agent_is_a_partial_capsule(
    tmp_path: Path, stop: Any, second: type[BaseAgent]
) -> None:
    manifest, released = _drive(tmp_path, _sequence(second), stop)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "abandoned"
    assert released == ["own:test"]


def test_a_failing_sub_agent_read_to_the_end_fails_the_run(tmp_path: Path) -> None:
    async def _consume(events: Any) -> None:
        with pytest.raises(ValueError, match="boom"):
            await _read_all(events)

    manifest, _ = _drive(tmp_path, _sequence(_Raises), _consume)

    assert (manifest["status"], manifest["error"]["type"]) == ("failure", "ValueError")


def test_an_error_event_fails_an_abandoned_run(tmp_path: Path) -> None:
    agent = SequentialAgent(name="seq", sub_agents=[_Refused(name="a1"), _Says(name="a2")])

    manifest, _ = _drive(tmp_path, agent, _break)

    assert (manifest["status"], manifest["error"]["type"]) == ("failure", "AdkEventError")


def test_a_run_read_to_the_end_is_a_success(tmp_path: Path) -> None:
    manifest, released = _drive(tmp_path, _sequence(_Says), _read_all)

    assert (manifest["status"], manifest["exit_code"]) == ("success", 0)
    assert released == ["own:test"]


def test_a_run_inside_the_callers_except_block_is_a_success(tmp_path: Path) -> None:
    async def _consume(events: Any) -> None:
        try:
            raise KeyError("earlier")
        except KeyError:
            await _read_all(events)

    manifest, _ = _drive(tmp_path, _sequence(_Says), _consume)

    assert manifest["status"] == "success"


@pytest.mark.parametrize("stop", [_break, _raise_in_body, _aclose])
def test_stopping_at_an_llm_agents_answer_is_a_success(tmp_path: Path, stop: Any) -> None:
    """``if event.is_final_response(): break`` on a lone ``LlmAgent`` leaves nothing unrun."""
    agent = LlmAgent(name="one", model=_AnsweringModel(model="fake"))

    manifest, _ = _drive(tmp_path, agent, stop)

    assert manifest["status"] == "success"
    assert "partial_reason" not in manifest["metadata"]


def test_stopping_at_a_tool_call_is_a_partial_capsule(tmp_path: Path) -> None:
    agent = LlmAgent(name="one", model=_ToolCallingModel(model="fake"), tools=[lookup])

    manifest, _ = _drive(tmp_path, agent, _break)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "abandoned"


@pytest.mark.parametrize(
    "agent",
    [
        LlmAgent(name="slow", model=_SlowModel(model="fake")),
        _Hangs(name="hangs"),
        _sequence(_Hangs),
    ],
    ids=["llm_agent", "custom_agent", "sequential_agent"],
)
def test_a_timeout_in_the_callers_task_closes_the_run_at_once(
    tmp_path: Path, agent: BaseAgent
) -> None:
    """The capsule is written and the hooks are free before the caller goes on."""
    seen: list[str] = []

    async def _consume(events: Any) -> None:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.3):
                await _read_all(events)
        # No await here: what the caller does next must not reach this capsule.
        (path,) = tmp_path.glob("*/capsule.yaml")
        seen.append(yaml.safe_load(path.read_text())["status"])

    manifest, released = _drive(tmp_path, agent, _consume)

    assert seen == ["partial"]
    assert manifest["metadata"]["partial_reason"] == "cancelled"
    assert released == ["own:test"]


@pytest.mark.parametrize("how", ["timeout", "task_cancel"])
@pytest.mark.parametrize(
    "build", [_transfer_to_a_slow_model, _transfer_to_a_slow_tool, _slow_before_agent]
)
def test_a_cancellation_outside_the_first_agent_is_partial_and_at_once(
    tmp_path: Path, build: Any, how: str
) -> None:
    """A transfer target is not nested in the first agent; a ``before_agent_callback``
    runs before ADK will report that agent's end. Neither is an error of the run."""
    if build is _slow_before_agent:  # only ADK's abort event reaches the adapter here
        pytest.importorskip("google.adk.events._abort_events")
    cancel = _Cancel()
    seen: list[str] = []

    def _capsule_now() -> None:
        (path,) = tmp_path.glob("*/capsule.yaml")
        seen.append(yaml.safe_load(path.read_text())["status"])

    async def _consume(events: Any) -> None:
        if how == "timeout":
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(None) as deadline:
                    cancel.now = lambda: deadline.reschedule(0)
                    await _read_all(events)
        else:
            consumer = asyncio.create_task(_read_all(events))
            cancel.now = consumer.cancel
            with pytest.raises(asyncio.CancelledError):
                await consumer
        _capsule_now()

    manifest, released = _drive(tmp_path, build(cancel), _consume)

    assert seen == ["partial"]
    assert manifest["metadata"]["partial_reason"] == "cancelled"
    assert "error" not in manifest
    assert released == ["own:test"]


def test_a_run_stopped_with_abort_signal_is_partial_not_a_failure(tmp_path: Path) -> None:
    cancel = _Cancel()
    abort: list[asyncio.Event] = []

    async def _consume(events: Any) -> None:
        abort.append(asyncio.Event())
        cancel.now = abort[0].set
        async for _ in events(abort_signal=abort[0]):
            pass

    manifest, released = _drive(tmp_path, _transfer_to_a_slow_model(cancel), _consume)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "cancelled"
    assert "error" not in manifest
    assert released == ["own:test"]


def test_an_agents_own_timeout_does_not_close_the_run(tmp_path: Path) -> None:
    agent = _GivesUpOnAChild(name="parent", sub_agents=[_Hangs(name="child")])

    manifest, released = _drive(tmp_path, agent, _read_all)

    assert manifest["status"] == "success"
    assert released == ["own:test"]


def test_a_failing_parallel_branch_is_a_failure_not_a_cancellation(tmp_path: Path) -> None:
    """The sibling branch is cancelled; the run failed."""
    agent = ParallelAgent(name="par", sub_agents=[_Raises(name="a1"), _Hangs(name="a2")])

    async def _consume(events: Any) -> None:
        with pytest.raises(Exception):  # noqa: B017 -- ADK chooses the wrapper type
            await _read_all(events)

    manifest, _ = _drive(tmp_path, agent, _consume)

    assert manifest["status"] == "failure"


async def _until_timed_out(events: Any, cancel: _Cancel) -> None:
    """Read until *cancel* fires a timeout the caller catches, in a task that then ends."""

    async def _body() -> None:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(None) as deadline:
                cancel.now = lambda: deadline.reschedule(0)
                await _read_all(events)

    await asyncio.create_task(_body())


def test_a_timeout_in_the_agents_after_callback_is_not_a_success(tmp_path: Path) -> None:
    cancel = _Cancel()

    async def _after(callback_context: Any) -> None:
        await cancel.hang()

    agent = LlmAgent(
        name="one", model=_AnsweringModel(model="fake"), after_agent_callback=_after
    )

    manifest, _ = _drive(tmp_path, agent, lambda events: _until_timed_out(events, cancel))

    assert manifest["status"] == "partial"


def test_a_timeout_in_an_earlier_plugins_after_run_is_not_a_success(tmp_path: Path) -> None:
    """NovaFabric's ``after_run`` is never reached, and the task ends normally."""
    cancel = _Cancel()
    agent = LlmAgent(name="one", model=_AnsweringModel(model="fake"))

    manifest, released = _drive(
        tmp_path, agent, lambda events: _until_timed_out(events, cancel),
        first=(_SlowAfterRun(cancel),),
    )

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "no_final_response"
    assert released == ["own:test"]


def test_a_transfer_is_closed_at_once_when_the_abort_event_is_not_seen(tmp_path: Path) -> None:
    cancel = _Cancel()

    manifest, _ = _drive(
        tmp_path, _transfer_to_a_slow_model(cancel),
        lambda events: _until_timed_out(events, cancel), first=(_TakesEvents(),),
    )

    # closed by the transfer target unwinding; the task's end would say otherwise
    assert manifest["metadata"]["partial_reason"] == "cancelled"


def test_a_task_that_ends_right_after_break_does_not_say_success(tmp_path: Path) -> None:
    """ADK has not closed the generator yet: this looks like a caught timeout."""
    agent = LlmAgent(name="one", model=_AnsweringModel(model="fake"))

    async def _consume(events: Any) -> None:
        await asyncio.create_task(_break(events))

    manifest, _ = _drive(tmp_path, agent, _consume)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "no_final_response"


def test_closing_the_stream_before_the_task_ends_records_the_answer(tmp_path: Path) -> None:
    agent = LlmAgent(name="one", model=_AnsweringModel(model="fake"))

    async def _consume(events: Any) -> None:
        async def _body() -> None:
            async with aclosing(events()) as stream:
                async for _ in stream:
                    break

        await asyncio.create_task(_body())

    manifest, _ = _drive(tmp_path, agent, _consume)

    assert manifest["status"] == "success"


def test_break_before_an_after_agent_callback_has_run_is_partial(tmp_path: Path) -> None:
    async def _after(callback_context: Any) -> None:
        return None

    agent = LlmAgent(
        name="one", model=_AnsweringModel(model="fake"), after_agent_callback=_after
    )

    manifest, _ = _drive(tmp_path, agent, _aclose)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "abandoned"


def test_the_sync_runners_caller_stopping_during_a_tool_is_abandoned(tmp_path: Path) -> None:
    async def wait() -> str:
        """Wait."""
        await asyncio.sleep(60)
        return "done"  # pragma: no cover

    agent = LlmAgent(
        name="one", model=_ToolCallingModel(model="fake", tool="wait"),
        tools=[FunctionTool(wait)],
    )

    async def _consume(events: Any) -> None:
        def _first_event_only() -> None:
            stream = events.sync()
            next(stream)
            time.sleep(0.5)  # let the tool start
            stream.close()

        await asyncio.to_thread(_first_event_only)

    manifest, _ = _drive(tmp_path, agent, _consume)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "abandoned"


class _Model(BaseLlm):
    """Plays *script*: a response, or an exception the model call raises."""

    script: list[Any]

    async def generate_content_async(
        self, llm_request: Any, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        yield LlmResponse(content=item)


def _llm(name: str = "one", *script: Any, **kwargs: Any) -> LlmAgent:
    return LlmAgent(
        name=name, model=_Model(model="fake", script=list(script or [_text("answer")])), **kwargs
    )


def _call(name: str, **args: Any) -> types.Content:
    return _content(types.Part(function_call=types.FunctionCall(name=name, args=args)))


async def cancels() -> str:
    """Await something that was cancelled: the error comes from inside the tool."""
    inner = asyncio.create_task(asyncio.sleep(10))
    inner.cancel()
    await inner
    return "never"  # pragma: no cover


@pytest.mark.parametrize(
    "build",
    [
        lambda: _llm("one", asyncio.CancelledError()),
        lambda: _llm("one", _call("cancels"), tools=[cancels]),
        lambda: _llm("one", _call("lookup"), asyncio.CancelledError(), tools=[lookup]),
        lambda: _llm(
            "r", _call("transfer_to_agent", agent_name="c"),
            sub_agents=[_llm("c", asyncio.CancelledError())],
        ),
        lambda: ParallelAgent(
            name="par", sub_agents=[_llm("a1", asyncio.CancelledError()), _llm("a2")]
        ),
    ],
    ids=["model", "tool", "second_model_call", "transfer_target", "parallel_branch"],
)
def test_a_cancellation_adk_swallows_is_not_a_success(tmp_path: Path, build: Any) -> None:
    """The stream ends as usual and the caller sees no error."""
    manifest, released = _drive(tmp_path, build(), _read_all)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "cancelled"
    assert released == ["own:test"]


class _Executor(BaseCodeExecutor):
    def execute_code(self, invocation_context: Any, code_execution_input: Any) -> Any:
        return CodeExecutionResult(stdout="4\n")


async def _stop_at_final(events: Any) -> None:
    async with aclosing(events()) as stream:
        async for event in stream:
            if event.is_final_response():
                break


def _with_code() -> LlmAgent:
    return _llm(
        "one", _text("```python\nprint(2+2)\n```"), _text("4"), code_executor=_Executor()
    )


def skip_and_transfer(tool_context: Any) -> str:
    """Hand over, without summarizing."""
    tool_context.actions.skip_summarization = True
    tool_context.actions.transfer_to_agent = "helper"
    return "ok"


def _hands_over() -> LlmAgent:
    return _llm(
        "r", _call("skip_and_transfer"), tools=[skip_and_transfer], sub_agents=[_llm("helper")]
    )


@pytest.mark.parametrize("build", [_with_code, _hands_over], ids=["code_to_run", "transfer"])
def test_a_final_response_with_work_behind_it_is_not_an_answer(
    tmp_path: Path, build: Any
) -> None:
    """``is_final_response()`` holds for both events, and nothing has run yet."""
    manifest, _ = _drive(tmp_path, build(), _stop_at_final)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "abandoned"


class _Number(BaseModel):
    x: int


def skip(tool_context: Any) -> str:
    """The tool's result is the answer."""
    tool_context.actions.skip_summarization = True
    return "raw"


def silent() -> None:
    """Answer later."""


class _Escalates(BaseAgent):
    async def _run_async_impl(self, ctx: Any) -> AsyncGenerator[Any, None]:
        yield Event(
            author=self.name, invocation_id=ctx.invocation_id,
            actions=EventActions(escalate=True),
        )


class _OnlyState(BaseAgent):
    async def _run_async_impl(self, ctx: Any) -> AsyncGenerator[Any, None]:
        yield Event(
            author=self.name, invocation_id=ctx.invocation_id,
            actions=EventActions(state_delta={"k": 1}),
        )


@pytest.mark.parametrize(
    "build",
    [
        _with_code,  # needs ADK 2.15 or later: older ones want an artifact service
        _hands_over,
        lambda: _llm("one", _content(types.Part(
            inline_data=types.Blob(mime_type="image/png", data=b"x")
        ))),
        lambda: _llm("one", _text('{"x": 1}'), output_schema=_Number),
        lambda: _llm("one", _call("skip"), tools=[skip]),
        lambda: _llm("one", _call("silent"), tools=[LongRunningFunctionTool(silent)]),
        lambda: LoopAgent(
            name="loop", max_iterations=3, sub_agents=[_llm("a1"), _Escalates(name="check")]
        ),
        lambda: SequentialAgent(
            name="seq", sub_agents=[_Says(name="a1"), _OnlyState(name="a2")]
        ),
    ],
    ids=[
        "code_executor", "transfer", "data", "output_schema", "skip_summarization",
        "long_running", "escalate", "state_after_answer",
    ],
)
def test_an_ordinary_run_read_to_the_end_is_a_success(tmp_path: Path, build: Any) -> None:
    manifest, _ = _drive(tmp_path, build(), _read_all)

    assert manifest["status"] == "success"
    assert "partial_reason" not in manifest["metadata"]


class _FirstAnswerWins(BaseAgent):
    """Yields the first sub-agent's answer, then cancels the others."""

    async def _run_async_impl(self, ctx: Any) -> AsyncGenerator[Any, None]:
        async def collect(agent: BaseAgent) -> list[Any]:
            return [event async for event in agent.run_async(ctx)]

        tasks = [asyncio.create_task(collect(agent)) for agent in self.sub_agents]
        done, rest = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for event in done.pop().result():
            yield event
        for task in rest:
            task.cancel()
        await asyncio.gather(*rest, return_exceptions=True)


class _FallsBack(BaseAgent):
    """Gives its first sub-agent a time limit, then asks the second."""

    async def _run_async_impl(self, ctx: Any) -> AsyncGenerator[Any, None]:
        try:
            async with asyncio.timeout(0.05):
                async for event in self.sub_agents[0].run_async(ctx):
                    yield event  # pragma: no cover
        except TimeoutError:
            async for event in self.sub_agents[1].run_async(ctx):
                yield event


@pytest.mark.parametrize("parent", [_FirstAnswerWins, _FallsBack])
def test_an_agent_its_parent_drops_does_not_spoil_the_answer(
    tmp_path: Path, parent: type[BaseAgent]
) -> None:
    agent = parent(name="p", sub_agents=[_Hangs(name="slow"), _Says(name="fast")])

    manifest, _ = _drive(tmp_path, agent, _read_all)

    assert manifest["status"] == "success"


async def _inside_a_handled_cancellation(events: Any) -> None:
    try:
        raise asyncio.CancelledError
    except asyncio.CancelledError:
        await _read_all(events)


async def _read_on_inside_a_handler(events: Any) -> None:
    stream = events()
    await anext(stream)
    try:
        raise ValueError("earlier")
    except ValueError:
        async for _ in stream:
            pass


@pytest.mark.parametrize("consume", [_inside_a_handled_cancellation, _read_on_inside_a_handler])
def test_what_the_caller_is_handling_is_not_the_runs(tmp_path: Path, consume: Any) -> None:
    manifest, _ = _drive(tmp_path, _sequence(_Says), consume)

    assert manifest["status"] == "success"


class _LiveConnection(BaseLlmConnection):
    """One audio turn: audio, which ADK does not keep, and the end of the turn."""

    def __init__(self) -> None:
        self.closed = asyncio.Event()

    async def send_history(self, history: Any) -> None:
        pass

    async def send_content(self, content: Any) -> None:
        pass

    async def send_realtime(self, blob: Any) -> None:
        pass

    async def send_context_update(self, **kwargs: Any) -> None:
        pass

    async def close(self) -> None:
        self.closed.set()

    async def receive(self) -> AsyncGenerator[LlmResponse, None]:
        if not self.closed.is_set():
            yield LlmResponse(content=_content(
                types.Part(inline_data=types.Blob(mime_type="audio/pcm", data=b"x"))
            ))
            yield LlmResponse(turn_complete=True)
        await self.closed.wait()


class _LiveModel(BaseLlm):
    async def generate_content_async(
        self, llm_request: Any, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        raise NotImplementedError  # pragma: no cover
        yield

    @asynccontextmanager
    async def connect(self, llm_request: Any) -> Any:
        yield _LiveConnection()


def test_a_completed_audio_live_run_is_a_success(tmp_path: Path) -> None:
    async def _consume(events: Any) -> None:
        queue = LiveRequestQueue()
        asyncio.get_running_loop().call_later(0.3, queue.close)
        async for _ in events.live(live_request_queue=queue):
            pass

    agent = LlmAgent(name="one", model=_LiveModel(model="fake"))
    manifest, _ = _drive(tmp_path, agent, _consume)

    assert manifest["status"] == "success"


def test_a_run_that_only_writes_state_has_no_answer(tmp_path: Path) -> None:
    manifest, _ = _drive(tmp_path, _OnlyState(name="st"), _read_all)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "no_final_response"


class _SlowAfterAgent(BasePlugin):
    def __init__(self) -> None:
        super().__init__(name="slow_after_agent")

    async def after_agent_callback(self, *, agent: Any, callback_context: Any) -> None:
        await asyncio.sleep(0.3)


def test_the_sync_runners_caller_stopping_at_the_answer_is_a_success(tmp_path: Path) -> None:
    """ADK's clean-up cancels the agent that is still closing; the answer stands."""

    async def _consume(events: Any) -> None:
        def _until_final() -> None:
            stream = events.sync()
            for event in stream:
                if event.is_final_response():
                    break
            stream.close()

        await asyncio.to_thread(_until_final)

    # registered after NovaFabric's, so that NovaFabric's callbacks are still asked first
    manifest, _ = _drive(tmp_path, _llm(), _consume, last=(_SlowAfterAgent(),))

    assert manifest["status"] == "success"
