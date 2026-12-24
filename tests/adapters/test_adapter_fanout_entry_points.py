"""CrewAI and AutoGen entry points that reached the model without writing a capsule.

``Crew.kickoff_for_each`` (and its async twins) runs a *copy* of the crew per input,
``akickoff`` was not wrapped, and AG2's recipient-less ``run`` chats from a temporary
executor agent. The frameworks are not installed here: stand-ins with their shapes.
"""
from __future__ import annotations

import asyncio
import contextlib
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from pydantic import BaseModel


@pytest.fixture(autouse=True)
def _frameworks_present() -> Iterator[None]:
    with (
        patch.dict(sys.modules, {"crewai": MagicMock(), "autogen": MagicMock()}),
        patch("novafabric.adapters._capsule.capture_environment", return_value={}),
        patch("novafabric.capture.hooks.install_all"),
        patch("novafabric.capture.hooks.uninstall_all"),
    ):
        yield


def _manifests(tmp_path: Path) -> list[dict[str, Any]]:
    return [yaml.safe_load(p.read_text()) for p in sorted(tmp_path.rglob("capsule.yaml"))]


def _summary(tmp_path: Path) -> list[tuple[str, str]]:
    return [(m["metadata"]["entry_point"], m["status"]) for m in _manifests(tmp_path)]


class Crew(BaseModel):
    """``crewai.Crew``: a pydantic model that fans out over copies of itself."""

    stream: bool = False

    def copy(self) -> Crew:  # type: ignore[override]
        return type(self)(**self.model_dump())

    def kickoff(self, inputs: dict[str, Any] | None = None) -> Any:
        if self.stream:
            return self._chunks(inputs)
        if inputs == {"n": "bad"}:
            raise KeyError("bad")
        return inputs

    def _chunks(self, inputs: Any) -> Iterator[Any]:
        self.stream = False
        try:
            yield self.kickoff(inputs)
        finally:
            self.stream = True

    async def akickoff(self, inputs: dict[str, Any] | None = None) -> Any:
        return inputs

    def kickoff_for_each(self, inputs: list[dict[str, Any]]) -> list[Any]:
        return [self.copy().kickoff(inputs=i) for i in inputs]

    async def akickoff_for_each(self, inputs: list[dict[str, Any]]) -> list[Any]:
        return list(await asyncio.gather(*(self.copy().akickoff(i) for i in inputs)))


def _crew(tmp_path: Path, **fields: Any) -> Any:
    from novafabric.adapters.crewai import wrap_crew

    return wrap_crew(Crew(**fields), data_dir=tmp_path)


def test_kickoff_for_each_writes_one_capsule_per_input(tmp_path: Path) -> None:
    assert _crew(tmp_path).kickoff_for_each([{"n": 1}, {"n": 2}]) == [{"n": 1}, {"n": 2}]
    assert _summary(tmp_path) == [("kickoff", "success")] * 2


def test_a_failing_input_keeps_its_exception_and_is_recorded(tmp_path: Path) -> None:
    with pytest.raises(KeyError, match="bad"):
        _crew(tmp_path).kickoff_for_each([{"n": "bad"}])
    assert _summary(tmp_path) == [("kickoff", "failure")]


def test_akickoff_and_its_fan_out_are_captured(tmp_path: Path) -> None:
    crew = _crew(tmp_path)
    assert asyncio.run(crew.akickoff({"n": 0})) == {"n": 0}
    assert asyncio.run(crew.akickoff_for_each([{"n": 1}, {"n": 2}])) == [{"n": 1}, {"n": 2}]
    assert _summary(tmp_path) == [("akickoff", "success")] * 3


def test_a_streaming_crew_writes_no_empty_extra_capsule(tmp_path: Path) -> None:
    stream = _crew(tmp_path, stream=True).kickoff({"n": 1})
    assert _manifests(tmp_path) == []
    assert list(stream) == [{"n": 1}]
    assert _summary(tmp_path) == [("kickoff", "success")]


class Agent:
    """AG2 ``ConversableAgent``: ``run`` without a recipient chats from an executor."""

    def __init__(self, name: str = "a") -> None:
        self.name = name
        self.run_executor: Agent | None = None

    def initiate_chat(self, recipient: Agent, message: str) -> str:
        if message == "bad":
            raise KeyError("bad")
        return message

    @contextlib.contextmanager
    def _create_or_get_executor(self) -> Iterator[Agent]:
        self.run_executor = self.run_executor or Agent("executor")
        yield self.run_executor

    def run(self, message: str) -> list[Any]:
        out: list[Any] = []

        def chat() -> None:
            with self._create_or_get_executor() as executor:
                try:
                    out.append(executor.initiate_chat(self, message=message))
                except KeyError as exc:
                    out.append(exc)

        thread = threading.Thread(target=chat)
        thread.start()
        thread.join()
        return out


def test_run_without_a_recipient_is_captured_once_per_run(tmp_path: Path) -> None:
    from novafabric.adapters.autogen import wrap_agent

    agent = wrap_agent(Agent(), data_dir=tmp_path)
    assert agent.run("hi") == ["hi"]
    assert isinstance(agent.run("bad")[0], KeyError)
    assert sorted(_summary(tmp_path)) == [
        ("initiate_chat", "failure"),
        ("initiate_chat", "success"),
    ]
