"""An OpenAI Agents run that raised never reads ``success``.

The SDK puts no error on the agent span for a ``ModelBehaviorError`` (it sits on the
turn span) and none at all for the caller's own exception inside ``with trace(...)``,
so both were recorded as ``success``. The exception unwinding through the trace, or
through the run's task and agent spans, is what says the run raised.

Real ``Runner``, an in-process model, and a trace provider of its own that holds only
the NovaFabric processor: nothing is exported.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

pytest.importorskip("agents")

from agents import (  # noqa: E402
    Agent,
    Model,
    ModelResponse,
    RunConfig,
    Runner,
    Usage,
    function_tool,
    trace,
)
from agents.exceptions import ModelBehaviorError  # noqa: E402
from agents.tracing.provider import DefaultTraceProvider  # noqa: E402
from openai.types.responses import (  # noqa: E402
    Response,
    ResponseCompletedEvent,
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)
from pydantic import BaseModel  # noqa: E402

from novafabric.adapters.openai_agents import NovaCapsuleTracingProcessor  # noqa: E402


def _says(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(
        id="m", type="message", role="assistant", status="completed",
        content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
    )


def _calls(name: str, arguments: str = "{}") -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(
        type="function_call", id="f", call_id="c", name=name, arguments=arguments
    )


class _Scripted(Model):
    """Answers with *turns* in order, after *delay* seconds."""

    def __init__(self, *turns: Any, delay: float = 0.0) -> None:
        self._turns, self._delay = list(turns), delay

    async def get_response(self, *args: Any, **kwargs: Any) -> ModelResponse:
        await asyncio.sleep(self._delay)
        return ModelResponse(output=[self._turns.pop(0)], usage=Usage(), response_id=None)

    async def stream_response(self, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(self._delay)
        yield ResponseCompletedEvent(
            type="response.completed", sequence_number=0,
            response=Response(
                id="r", created_at=0, model="m", object="response",
                output=[self._turns.pop(0)], tool_choice="auto", tools=[],
                parallel_tool_calls=False,
            ),
        )


class _Out(BaseModel):
    x: int


def _unknown_tool() -> Agent[Any]:
    return Agent(name="a", model=_Scripted(_calls("nope")))


def _unparsable_output() -> Agent[Any]:
    return Agent(name="a", model=_Scripted(_says("not json")), output_type=_Out)


def _answers() -> Agent[Any]:
    return Agent(name="a", model=_Scripted(_says("hello")))


async def _run(agent: Agent[Any], **kwargs: Any) -> None:
    await Runner.run(agent, "q", **kwargs)


async def _run_sync(agent: Agent[Any], **kwargs: Any) -> None:
    await asyncio.to_thread(Runner.run_sync, agent, "q", **kwargs)


async def _run_streamed(agent: Agent[Any], **kwargs: Any) -> None:
    async for _ in Runner.run_streamed(agent, "q", **kwargs).stream_events():
        pass


@pytest.fixture
def capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[Callable[[], Coroutine[Any, Any, None]]], dict[str, Any]]:
    provider = DefaultTraceProvider()
    provider.register_processor(NovaCapsuleTracingProcessor(tmp_path))
    provider.set_disabled(False)
    monkeypatch.setattr("agents.tracing.setup.GLOBAL_TRACE_PROVIDER", provider)

    def _capture(body: Callable[[], Coroutine[Any, Any, None]]) -> dict[str, Any]:
        with (
            patch("novafabric.adapters.openai_agents.capture_environment", return_value={}),
            patch("novafabric.capture.hooks.install_all"),
            patch("novafabric.capture.hooks.uninstall_all"),
        ):
            asyncio.run(body())
        (path,) = tmp_path.rglob("capsule.yaml")
        manifest: dict[str, Any] = yaml.safe_load(path.read_text())
        return manifest

    return _capture


@pytest.mark.parametrize("run", [_run, _run_sync, _run_streamed])
@pytest.mark.parametrize("agent", [_unknown_tool, _unparsable_output])
def test_a_model_behavior_error_fails_the_run(capsule: Any, run: Any, agent: Any) -> None:
    async def _body() -> None:
        with pytest.raises(ModelBehaviorError):
            await run(agent())

    manifest = capsule(_body)

    assert (manifest["status"], manifest["exit_code"]) == ("failure", 1)
    assert manifest["error"]["type"] == "ModelBehaviorError"


@pytest.mark.parametrize("task_spans", [True, False])
@pytest.mark.parametrize("run", [_run, _run_streamed])
def test_a_run_error_caught_inside_the_callers_trace_still_fails_it(
    capsule: Any, run: Any, task_spans: bool
) -> None:
    config = RunConfig(tracing={"include_task_and_turn_spans": task_spans})

    async def _body() -> None:
        with trace("wf"):
            with pytest.raises(ModelBehaviorError):
                await run(_unknown_tool(), run_config=config)

    assert capsule(_body)["status"] == "failure"


@pytest.mark.parametrize("ran_first", [True, False])
def test_the_callers_exception_inside_a_trace_fails_it(capsule: Any, ran_first: bool) -> None:
    async def _body() -> None:
        with pytest.raises(ValueError, match="after"):
            with trace("wf"):
                if ran_first:
                    await _run(_answers())
                raise ValueError("after")

    manifest = capsule(_body)

    assert (manifest["status"], manifest["error"]["type"]) == ("failure", "ValueError")


@pytest.mark.parametrize("run", [_run, _run_sync, _run_streamed])
def test_a_run_that_answers_is_a_success(capsule: Any, run: Any) -> None:
    manifest = capsule(lambda: run(_answers()))

    assert (manifest["status"], manifest["exit_code"]) == ("success", 0)
    assert "error" not in manifest


def test_an_exception_already_being_handled_is_not_the_runs(capsule: Any) -> None:
    async def _body() -> None:
        try:
            raise KeyError("earlier")
        except KeyError:
            with trace("wf"):
                await _run(_answers())

    assert capsule(_body)["status"] == "success"


def test_a_failed_nested_agent_run_the_outer_one_survived(capsule: Any) -> None:
    sub = _unknown_tool().as_tool(tool_name="sub", tool_description="d")
    outer = Agent(
        name="outer",
        model=_Scripted(_calls("sub", '{"input": "q"}'), _says("ok")),
        tools=[sub],
    )

    assert capsule(lambda: _run(outer))["status"] == "success"


def test_a_tool_error_fed_back_to_the_model_is_not_a_failure(capsule: Any) -> None:
    @function_tool
    def flaky() -> str:
        raise RuntimeError("tool broke")

    agent = Agent(name="a", model=_Scripted(_calls("flaky"), _says("ok")), tools=[flaky])

    assert capsule(lambda: _run(agent))["status"] == "success"


def test_a_timeout_caught_inside_the_callers_trace_is_partial(capsule: Any) -> None:
    slow = Agent(name="a", model=_Scripted(_says("late"), delay=60))

    async def _body() -> None:
        with trace("wf"):
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.2):
                    await _run(slow)

    manifest = capsule(_body)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "cancelled"


def test_a_generator_abandoned_inside_a_trace_is_partial(capsule: Any) -> None:
    async def _body() -> None:
        def _steps() -> Any:
            with trace("wf"):
                yield 1
                yield 2  # pragma: no cover

        for _ in _steps():
            break

    manifest = capsule(_body)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "abandoned"
